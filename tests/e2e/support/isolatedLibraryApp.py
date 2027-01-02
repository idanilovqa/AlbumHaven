from __future__ import annotations

import argparse
from html import escape
import hashlib
import json
import math
import os
import re
import random
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urlparse

# Each harness step of a cold start is timed from here, before the app package loads (P9-CI-037).
_PROCESS_STARTED = time.perf_counter()


def _prepare_timing(step: str) -> None:
    """Report on stderr how long this process took to reach a harness step."""
    elapsed_ms = round((time.perf_counter() - _PROCESS_STARTED) * 1000)
    print(f"[isolated-app-prepare] {json.dumps({'step': step, 'ms': elapsed_ms})}", file=sys.stderr, flush=True)


# Each step of a clean stop is timed from the runner's shutdown request (P9-CI-038).
_shutdown_requested_at: float | None = None


def _shutdown_timing(step: str) -> None:
    """Report on stderr how long after the shutdown request this process reached a step of its stop."""
    if _shutdown_requested_at is None:
        return
    elapsed_ms = round((time.perf_counter() - _shutdown_requested_at) * 1000)
    print(f"[isolated-app-shutdown] {json.dumps({'step': step, 'ms': elapsed_ms})}", file=sys.stderr, flush=True)

ROOT = Path(__file__).resolve().parents[3]
# This process's exit code when its background worker did not exit by itself within its stop time and was
# killed (scripts/run-playwright.cjs reads it after a clean stop).
WORKER_KILLED_EXIT_CODE = 87
PROVIDER_FIXTURE_POLL_SECONDS = 0.05
FIXTURE_PATH = ROOT / "tests" / "e2e" / "fixtures" / "idleMemoryBudget.json"
APPROVED_COVER_METADATA_PATH = ROOT / "tests" / "e2e" / "fixtures" / "approvedCoverFixtures.json"
TRACK_DESCRIPTION = " ".join(
    (
        "Progressive", "album", "detail", "payload", "kept", "large", "on", "purpose",
        "to", "exercise", "idle", "memory", "compaction",
    )
)
_TEMP_PREFIX = "album-haven-e2e-"
_PUBLIC_COVER_FIXTURE_HOST = "cover-fixture.example"
_NO_WINDOW_CREATION_FLAGS = (
    getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if os.name == "nt"
    else 0
)
JOSEPH_ARTIST = "Neal Morse"
JOSEPH_ALBUM = "Joseph: Part One - The Dreamer"
JOSEPH_YEAR = 2023
COVER_PERSISTENCE_ARTIST = "Synthetic Cover Artist"
COVER_PERSISTENCE_ALBUM = "Canonical Cover Fixture"
PROBLEMATIC_TRACK_ARTIST = "Neal Morse"
PROBLEMATIC_TRACK_ALBUM = "Neal Morse Plays Pink Floyd"
PROBLEMATIC_TRACK_TITLE = "Comfortably Numb"
PROBLEMATIC_TRACK_NUMBER = 18
PROBLEMATIC_TRACK_HEALTHY_TITLE = "Breathe"
PROBLEMATIC_TRACK_SIDEBAR_FIXTURE_COUNT = 8
PROBLEMATIC_METADATA_ARTIST = "Generated Problem Fixture"
PROBLEMATIC_ENCODING_ALBUM = "Encoding And Missing Metadata"
PROBLEMATIC_MISSING_METADATA_ALBUM = "Partial \ufffd Metadata And Cover"
PROBLEMATIC_LEGACY_IGNORED_ALBUM = "?"
PROBLEMATIC_LEGACY_IGNORED_YEAR = 2005
PROBLEMATIC_LEGACY_IGNORED_TRACK_COUNT = 18
PROBLEMATIC_PARTIAL_LEGACY_IGNORED_ALBUM = PROBLEMATIC_MISSING_METADATA_ALBUM
PROBLEMATIC_PARTIAL_LEGACY_IGNORED_TRACK_COUNT = 17
PROBLEMATIC_ENCODING_TRACK_TITLE = (
    "\u4200\u7200\u6f00\u6b00\u6500\u6e00\u2000\u4500\u6e00\u6300"
    "\u6f00\u6400\u6900\u6e00\u6700\u2000\u5300\u6900\u6700\u6e00"
    "\u6100\u6c00"
)
PROBLEMATIC_ENCODING_TRACK_ARTIST = (
    "\u5400\u7200\u6100\u6300\u6b00\u2000\u4100\u7200\u7400\u6900"
    "\u7300\u7400\u2000\u5300\u6900\u6700\u6e00\u6100\u6c00"
)
JOSEPH_COVER_FILENAME = "synthetic-player-artwork.png"
JOSEPH_COVER_SHA256 = "982c12c0697ed661a18f230290dc81a5a72a950cce2efb5ea8ee184f1693f491"
TRACK_CREDIT_ALBUM_ARTIST = "Various Artists"
TRACK_CREDIT_ALBUM = "Featured Signal Collection"
TRACK_CREDIT_TRACK_FIXTURES = (
    ("Clean Signal (feat. Featured Voice)", "Solo Voice"),
    ("Bright Signal featured Guest Two", "Ensemble Two"),
    ("Deep Signal featuring Guest Three", "Ensemble Three"),
    ("Open Signal feature Guest Four", "Ensemble Four"),
    ("Man and Machine", "U.D.O."),
)
BONUS_DURATION_FALSE_POSITIVE_ALBUM = "Rarity Outtakes Archive"
BONUS_DURATION_CONTROL_ALBUM = "Explicit Disc Label Control"
BONUS_DURATION_NUMERIC_MULTIDISC_ALBUM = "Ordinary Numeric Disc Control"
ORDINARY_TRACK_CREDIT_ARTIST = "Ария"
ORDINARY_TRACK_CREDIT_ALBUM = "Штиль Feature Credit"
ORDINARY_TRACK_CREDIT_TITLE = "Штиль (feat. U.D.O.)"
ORDINARY_ARTIST_MARKER_TRACK_TITLE = "Штиль"
ORDINARY_ARTIST_MARKER_TRACK_ARTIST = "Ария, U.D.O."
ORDINARY_GROUPED_FEATURE_TRACK_TITLE = "Grouped Feature Signal"
ORDINARY_GROUPED_FEATURE_TRACK_ARTIST = "Ария / Guest One / Guest Two / Guest One"
RATING_FIXTURE_ARTIST = "Album Rating Contract"
RATING_FIXTURE_YEAR = 2026
RATING_FIXTURES = (
    ("absent", "Rating Absent", None),
    ("malformed", "Rating Malformed", "not-a-rating"),
    ("zero", "Rating Zero", 0),
    ("out_of_range", "Rating Out Of Range", 11),
    ("numeric_authority", "Rating Numeric Authority", 3),
    ("cleared_authority", "Rating Cleared Authority", 6),
    ("import_candidate", "Rating Import Candidate", 7),
)
RATING_SCAN_DISCOVERY_ALBUM = "Rating Scan Discovery"
RATING_SCAN_DISCOVERY_TRACK = "New Tagged Rating"
RATING_SCAN_DISCOVERY_VALUE = 9
RARITY_FIXTURE_ARTIST = "E2E Rarity Artist"
RARITY_FIXTURE_ALBUM = "Two Track Rarity Fixture"
RARITY_FIXTURE_YEAR = 2026
RARITY_FIXTURE_TRACKS = (
    {
        "filename": "01 - Apply Rarity Here.mp3",
        "title": "Apply Rarity Here",
        "frequency_hz": 440,
    },
    {
        "filename": "02 - Remain Editable.mp3",
        "title": "Remain Editable",
        "frequency_hz": 660,
        "track_number": 3,
    },
)
TAG_RENAME_FIXTURE_ARTIST = RARITY_FIXTURE_ARTIST
TAG_RENAME_FIXTURE_ALBUM = "Queued Album Rename Fixture"
TAG_RENAME_FIXTURE_YEAR = 2026
TAG_RENAME_FIXTURE_TRACKS = tuple(
    {
        "filename": f"{track_number:02d} - Rename Track {track_number}.mp3",
        "title": f"Rename Track {track_number}",
        "frequency_hz": 300 + (track_number * 30),
    }
    for track_number in range(1, 19)
)

TAG_AUTO_NUMBER_FIXTURE_ALBUM = "Auto Number Selected Fixture"
TAG_AUTO_NUMBER_FIXTURE_YEAR = 2026
TAG_AUTO_NUMBER_FIXTURE_TRACKS = tuple(
    {
        "filename": f"{track_number:02d} - Auto Number Track {track_number}.mp3",
        "title": f"Auto Number Track {track_number}",
        "frequency_hz": 520 + (track_number * 10),
    }
    for track_number in range(1, 19)
)


def fixture_album_rating(
    rating_fixture: tuple[str, str, object] | None,
    artist_index: int,
    album_index: int,
) -> object:
    if rating_fixture is not None:
        return rating_fixture[2]
    generated_rating = (artist_index + album_index) % 11
    return generated_rating or None


TAG_BACKDROP_FIXTURE_ALBUM = "Backdrop Tag Editor Fixture"
TAG_BACKDROP_FIXTURE_YEAR = 2026
# This replaces the former 34-track balance slot, preserving the 7,200-track fixture total.
TAG_BACKDROP_FIXTURE_TRACKS = tuple(
    {
        "filename": f"{track_number:02d} - Backdrop Track {track_number}.mp3",
        "title": f"Backdrop Track {track_number}",
        "frequency_hz": 840 + (track_number * 10),
    }
    for track_number in range(1, 35)
)
TAG_SPLIT_FIXTURE_ALBUM = "Selected Track Split Fixture"
TAG_SPLIT_FIXTURE_TRACKS = tuple(
    {
        "filename": f"{track_number:02d} - Split Track {track_number}.mp3",
        "title": f"Split Track {track_number}",
        "frequency_hz": 360 + (track_number * 20),
    }
    for track_number in range(1, 19)
)
DDT_STUDIO_RECORDS_FIXTURE_ARTIST = "ДДТ"
DDT_STUDIO_RECORDS_PERSISTED_ALBUM_ARTIST = "Юрий Шевчук / ДДТ"
DDT_STUDIO_RECORDS_FIXTURE_ALBUM = "Студийные записи"
DDT_STUDIO_RECORDS_FIXTURE_YEAR = 1999
DDT_STUDIO_RECORDS_TOUCHED_TRACK_YEAR = 1990
DDT_STUDIO_RECORDS_TOUCHED_TRACK_NUMBERS = frozenset(range(1, 5))
DDT_STUDIO_RECORDS_YEARLESS_TRACK_NUMBERS = frozenset({9, 10, 11, 16})
PRELOADED_FIXTURE_PROFILES = frozenset(
    {"functional-core", "synthetic-large-library", "utility-problematic-files"}
)
GENERATED_FIXTURE_PROFILES = frozenset({"playback-media", "scan-library"})
# Provider artwork renderings shared by every attempt on a machine, keyed by content.
_ARTWORK_CACHE_DIRECTORY = "album-haven-e2e-artwork-cache"
MUSICBRAINZ_ARTIST_FIXTURES = {
    "0e2e0001-0000-4000-8000-000000000003": ("Compilation Signal Lead", "GB"),
    "0e2e0001-0000-4000-8000-000000000004": ("Compilation Signal Lead", "SE"),
    "0e2e0001-0000-4000-8000-000000000007": ("Album Rating Contract", "FI"),
    "0e2e0001-0000-4000-8000-000000000008": ("Functional Balance Artist 03", "US"),
    "0e2e0001-0000-4000-8000-000000000009": ("Compilation Signal Guest North", "CA"),
    "0e2e0001-0000-4000-8000-000000000010": ("Compilation Signal Guest South", "FI"),
    "0e2e0001-0000-4000-8000-000000000013": ("Compilation Signal Guest", "FI"),
    "0e2e0001-0000-4000-8000-000000000014": ("Provider Outage Artist", "US"),
    "0e2e0001-0000-4000-8000-000000000018": ("Control Signal Partner", "FI"),
    # MUSICBRAINZ_INFO_ARTIST, the band a saved MusicBrainz Info choice files its album under.
    "0e2e0001-0000-4000-8000-000000000031": ("Tidewater Signal", "SE"),
    # The bands of MUSICBRAINZ_UNTAGGED_RELEASES.
    "0e2e0001-0000-4000-8000-000000000055": ("Ember Lighthouse", "NO"),
    "0e2e0001-0000-4000-8000-000000000056": ("Vesper Mill", "DK"),
    "0e2e0001-0000-4000-8000-000000000057": ("Linden Quarry", "IS"),
    # The band of MUSICBRAINZ_OTHER_TITLE_RELEASES.
    "0e2e0001-0000-4000-8000-000000000068": ("Corvane Hollow", "FI"),
    # The artist of MUSICBRAINZ_OTHER_ARTIST_RELEASES.
    "0e2e0001-0000-4000-8000-000000000084": ("Tamsin Orrel", "IE"),
    # The artist of MUSICBRAINZ_SPOKEN_BITS_RELEASES.
    "0e2e0001-0000-4000-8000-000000000085": ("Oriel Vantongeren", "NL"),
    # The artist of MUSICBRAINZ_CORRECTED_RELEASES.
    "0e2e0001-0000-4000-8000-000000000080": ("Imre Pellworth", "HU"),
    # The artists of MUSICBRAINZ_DISC_JOIN_RELEASES.
    "0e2e0001-0000-4000-8000-000000000090": ("Halvard Quince", "NO"),
    "0e2e0001-0000-4000-8000-000000000091": ("Ivo Tarnwick", "GB"),
    "0e2e0001-0000-4000-8000-000000000092": ("Jonna Reefling", "SE"),
    "0e2e0001-0000-4000-8000-000000000093": ("Kester Valemont", "NZ"),
    "0e2e0001-0000-4000-8000-000000000094": ("Lumi Strandvik", "FI"),
}
MUSICBRAINZ_HYDRATION_MBID = "0e2e0001-0000-4000-8000-000000000013"
MUSICBRAINZ_OUTAGE_MBID = "0e2e0001-0000-4000-8000-000000000014"
MUSICBRAINZ_OUTAGE_GROUP_MBID = "0e2e0001-0000-4000-8000-000000000114"
MUSICBRAINZ_OUTAGE_RELEASE_MBID = "0e2e0001-0000-4000-8000-000000000214"
MUSICBRAINZ_OUTAGE_ARTIST = "Provider Outage Artist"
MUSICBRAINZ_OUTAGE_ALBUM = "Provider Outage Album"
# The release MusicBrainz Info verifies when one of these ids is pasted (FTC-MBID-009): credited to
# another artist than the album's, with the tracks the case's seed gives the album.
MUSICBRAINZ_INFO_ARTIST_MBID = "0e2e0001-0000-4000-8000-000000000031"
MUSICBRAINZ_INFO_GROUP_MBID = "0e2e0001-0000-4000-8000-000000000131"
MUSICBRAINZ_INFO_RELEASE_MBID = "0e2e0001-0000-4000-8000-000000000231"
MUSICBRAINZ_INFO_ARTIST = "Tidewater Signal"
MUSICBRAINZ_INFO_TITLE = "Lanterns on the Quay"
# Eighteen tracks, as each functional-core fixture album has.
MUSICBRAINZ_INFO_TRACKS = (
    ("Lantern Quay", 201), ("Salt in the Rigging", 247), ("Low Tide Choir", 188),
    ("The Harbour Clock", 263), ("Gulls over Wexmoor", 219), ("Last Ferry Out", 305),
    ("Pilot Light", 194), ("Wexmoor Breakwater", 231), ("Tarred Rope", 176),
    ("Moorings", 242), ("A Bell in the Fog", 288), ("Customs House", 207),
    ("Netmender's Waltz", 223), ("Starboard Lamp", 199), ("The Long Jetty", 274),
    ("Brine and Cedar", 215), ("Harbourmaster", 236), ("Lanterns on the Quay", 331),
)
# The releases that folders of untagged songs hold (FTC-MBID-055), by their ids' last two digits; their songs and
# seconds are those of tests/e2e/helpers/untaggedFoldersFixture.js.
MUSICBRAINZ_UNTAGGED_RELEASES = {
    55: ("Ember Lighthouse", "Glass Weather", (
        ("Paper Lantern Sky", 20), ("Nine Cold Bridges", 26), ("The Copper Rain", 32), ("Winter Telegraph", 38),
        ("Slow Meridian", 44))),
    56: ("Vesper Mill", "Orchard Radio", (
        ("Signal Tree", 23), ("A Room of Bells", 29), ("Grain Elevator Hymn", 35), ("Late Frost", 41),
        ("Goodnight Static", 47))),
    57: ("Linden Quarry", "Paper Atlas", (
        ("Folded Coast", 22), ("Margin of Snow", 28), ("Compass Rose Waltz", 34), ("Uncharted Porch", 40))),
}
# A release whose album has another title locally (FTC-MBID-068): no search by that title finds it, only its artist's
# releases list it. Its songs are those of tests/e2e/helpers/otherTitleAlbumFixture.js.
MUSICBRAINZ_OTHER_TITLE_RELEASES = {
    68: ("Corvane Hollow", "Night Ferry Almanac", (
        ("Lamplighter Reel", 20), ("Seven Tin Swallows", 25), ("The Orchard Tide", 30), ("Marrow and Pine", 35),
        ("Widow of the Weir", 28), ("Last Boat to Ansgar", 33))),
}
# A release whose album is tagged with another artist altogether (FTC-MBID-016): a search by the album's title finds it.
MUSICBRAINZ_OTHER_ARTIST_RELEASES = {
    84: ("Tamsin Orrel", "Cartwheel Meridian", (
        ("Bellfounder's Waltz", 21), ("Nine Grey Herons", 26), ("The Paper Lighthouse", 31), ("Quarry Lane", 24),
        ("Salt for the Ferryman", 29))),
}
# The releases with spoken bits between their songs (FTC-MBID-018); the songs are those of
# tests/e2e/helpers/spokenBitsAlbumFixture.js.
MUSICBRAINZ_SPOKEN_BITS_RELEASES = {
    85: ("Oriel Vantongeren", "The Tollkeeper Broadcast", (
        ("[dialogue]", 20), ("Kettle on the Landing", 27), ("[конферанс]", 23), ("Six Umbrellas", 31),
        ("Switchboard Lullaby", 35))),
    86: ("Oriel Vantongeren", "Nightwatch Exchange", (
        ("[dialogue]", 22), ("Candle for the Ferryman", 28), ("[конферанс]", 19), ("Paper Weathervane", 33),
        ("[dialogue]", 25), ("The Lamplighter's Waltz", 37))),
}
# The releases of albums whose tags differ from them (FTC-MBID-010); the songs are those of
# tests/e2e/helpers/correctedAlbumsFixture.js. 82 is the first recording of 83's album.
MUSICBRAINZ_CORRECTED_RELEASES = {
    80: ("Imre Pellworth", "Harrow Street: The Weir Sessions", (
        ("Tallow and Twine", 20), ("Eleven Doors Down", 24), ("The Glazier's Boy", 28), ("Kerosene Sunday", 22))),
    81: ("Imre Pellworth", "Salt Almanac", (
        ("Ropewalk", 21), ("A Tide Table for Two", 27), ("Brinework", 25), ("Signal from Oster Point", 31))),
    82: ("Imre Pellworth", "Winter Ledger", (
        ("Frost on the Tally", 41), ("Seventeen Candles Short", 52), ("The Clerk's Refrain", 47), ("Carry the One", 58))),
    83: ("Imre Pellworth", "Winter Ledger", (
        ("Frost on the Tally", 23), ("Seventeen Candles Short", 29), ("The Clerk's Refrain", 26), ("Carry the One", 33))),
}
# A release of two discs whose local albums are its discs, a folder each (FTC-MBID-078), and one of each artist whose
# albums wait to be matched behind it; the songs are those of tests/e2e/helpers/discJoinFixture.js.
MUSICBRAINZ_DISC_JOIN_RELEASES = {
    90: ("Halvard Quince", "Slate Harbour Nocturnes", (
        ("Anchor Bell", 20), ("The Tin Meridian", 26), ("Heron Weather", 32), ("Lamp Oil Hymn", 23),
        ("Farewell to Oster Quay", 29))),
    91: ("Ivo Tarnwick", "Gravel Almanac", (("Ditch Lily", 20), ("Second Hand Moon", 24))),
    92: ("Jonna Reefling", "Kelp and Copper", (("Undertow Letter", 21), ("Low Glass", 25))),
    93: ("Kester Valemont", "The Milk Train", (("Platform Nine Frost", 22), ("Churn", 26))),
    94: ("Lumi Strandvik", "Birch Telegraph", (("White Relay", 23), ("Snowed Under Ada", 27))),
}
# What such a release has otherwise than _musicbrainz_song_release gives it: the number of its artist and of its release
# group where they are not its own, its date, its group's first date, its note, and how many songs its first disc has
# when it has two.
MUSICBRAINZ_SONG_RELEASE_DETAILS = {
    90: {"first_disc": 3},
    80: {"date": "1987-03-02", "first": "1987-03-02"},
    81: {"artist": 80, "date": "2004-09-13", "first": "1993-06-07", "note": "2004 remix"},
    82: {"artist": 80, "date": "1991-10-21", "first": "1991-10-21"},
    83: {"artist": 80, "group": 82, "date": "2011-02-14", "first": "1991-10-21", "note": "re-recorded"},
    86: {"artist": 85},
}
# The releases an artist's own list names.
MUSICBRAINZ_LISTED_RELEASES = {**MUSICBRAINZ_OTHER_TITLE_RELEASES, **MUSICBRAINZ_CORRECTED_RELEASES,
                               **MUSICBRAINZ_SPOKEN_BITS_RELEASES, **MUSICBRAINZ_DISC_JOIN_RELEASES}
MUSICBRAINZ_SONG_RELEASES = {**MUSICBRAINZ_UNTAGGED_RELEASES, **MUSICBRAINZ_OTHER_ARTIST_RELEASES,
                             **MUSICBRAINZ_LISTED_RELEASES}
MUSICBRAINZ_HYDRATION_HEARTBEAT_SECONDS = 5.0


def classify_fixture_profile_mode(fixture_profile: str) -> str:
    normalized_profile = str(fixture_profile).strip()
    if normalized_profile in PRELOADED_FIXTURE_PROFILES:
        return "preloaded-release"
    if not normalized_profile or normalized_profile in GENERATED_FIXTURE_PROFILES:
        return "generated-isolated"
    raise RuntimeError(f"Unsupported isolated E2E fixture profile: {normalized_profile!r}.")


def fixture_profile_requires_provider_storage_policy_fixture(
    fixture_profile: str,
) -> bool:
    normalized_profile = str(fixture_profile).strip()
    return (
        normalized_profile not in GENERATED_FIXTURE_PROFILES
        and normalized_profile != "utility-problematic-files"
    )


DDT_STUDIO_RECORDS_FIXTURE_TRACKS = tuple(
    {
        "filename": f"{track_number:02d}. Студийная запись {track_number}.mp3",
        "title": f"Студийная запись {track_number}",
    }
    for track_number in range(1, 17)
)
DDT_REMIXES_FIXTURE_ALBUM = "Ремиксы"
DDT_REMIXES_FIXTURE_YEAR = 2000
DDT_REMIXES_FIXTURE_TRACKS = (
    {"filename": "01. Фонограммщик.mp3", "title": "Фонограммщик"},
    {"filename": "02. Террорист.mp3", "title": "Террорист"},
    {"filename": "03. Конвейер.mp3", "title": "Конвейер"},
    {"filename": "04. Храм.mp3", "title": "Храм"},
    {"filename": "05. Российское танго.mp3", "title": "Российское Танго"},
    {"filename": "06. В последнюю осень.mp3", "title": "В последнюю осень"},
    {
        "filename": "07. Милиционер в рок-клубе.mp3",
        "title": "Mилиционер в рок-клубе",
    },
    {"filename": "08. Революция.mp3", "title": "Революция"},
    {"filename": "09. Мальчик слепой.mp3", "title": "Мальчик слепой"},
    {"filename": "10. Это все.mp3", "title": "Это всё"},
)
DDT_GALLERY_ALBUMS = (
    (1982, "Свинья на радуге"),
    (1983, "Компромисс"),
    (1984, "Периферия"),
    (1985, "Время"),
    (1988, "Я получил эту роль"),
    (1990, "Оттепель"),
    (DDT_STUDIO_RECORDS_FIXTURE_YEAR, DDT_STUDIO_RECORDS_FIXTURE_ALBUM),
    (2000, "Метель Августа"),
    (DDT_REMIXES_FIXTURE_YEAR, DDT_REMIXES_FIXTURE_ALBUM),
    (2001, "Не вошедшее в альбомы"),
    (2002, "Вовочка"),
    (2002, "Единочество I"),
    (2003, "Единочество II. Живой"),
    (2003, "Песни"),
    (2005, "Пропавший без вести"),
    (2011, "Иначе"),
    (2014, "Прозрачный"),
    (2018, "Галя ходи"),
    (2021, "Творчество в пустоте"),
    (2022, "Творчество в пустоте 2"),
    (2023, "Сольник"),
)
_DDT_ORIGINAL_STUDIO_RECORDS_ENTRY = (
    DDT_STUDIO_RECORDS_FIXTURE_YEAR,
    DDT_STUDIO_RECORDS_FIXTURE_ALBUM,
)
_DDT_PRE_STUDIO_RECORDS_NEIGHBOURS = (
    (1991, "Пластун"),
    (1992, "Актриса Весна"),
    (1993, "Чёрный Пёс Петербург"),
    (1994, "Это всё"),
    (1996, "Любовь"),
    (1997, "Рождённый в СССР"),
    (1998, "Мир номер ноль (сингл)"),
    (1999, "Мир Номер Ноль"),
    (1999, "Просвистела"),
    (1999, "Публикация"),
)
_DDT_GALLERY_WITH_REAL_NEIGHBOURS = (
    *DDT_GALLERY_ALBUMS[:6],
    *_DDT_PRE_STUDIO_RECORDS_NEIGHBOURS,
    _DDT_ORIGINAL_STUDIO_RECORDS_ENTRY,
    *DDT_GALLERY_ALBUMS[7:],
)
DDT_GALLERY_TARGET_ALBUM_COUNT = 60
DDT_GALLERY_ALBUMS = (
    *_DDT_GALLERY_WITH_REAL_NEIGHBOURS,
    *(
        (2024 + (index // 2), f"DDT Archive Fixture {index + 1:02d}")
        for index in range(
            DDT_GALLERY_TARGET_ALBUM_COUNT - len(_DDT_GALLERY_WITH_REAL_NEIGHBOURS)
        )
    ),
)
DDT_STUDIO_RECORDS_FIXTURE_ALBUM_INDEX = DDT_GALLERY_ALBUMS.index(
    _DDT_ORIGINAL_STUDIO_RECORDS_ENTRY
)
DDT_REMIXES_FIXTURE_ALBUM_INDEX = DDT_GALLERY_ALBUMS.index(
    (DDT_REMIXES_FIXTURE_YEAR, DDT_REMIXES_FIXTURE_ALBUM)
)
TAG_SPARSE_ALBUM_FIXTURE_ALBUM = "Sparse Album Edit Fixture"
TAG_SPARSE_ALBUM_FIXTURE_DISPLAY_YEAR = 2000
TAG_SPARSE_ALBUM_FIXTURE_FILE_YEAR = 2001
TAG_SPARSE_TITLE_FIXTURE_ALBUM = "Sparse Title Edit Fixture"
TAG_SPARSE_TITLE_FIXTURE_YEAR = 2002
TAG_SPARSE_GENRE_FIXTURE_ALBUM = "Sparse Genre Edit Fixture"
TAG_SPARSE_GENRE_FIXTURE_YEAR = 2003
TAG_SPARSE_YEAR_FIXTURE_ALBUM = "Sparse Year Edit Fixture"
TAG_SPARSE_YEAR_FIXTURE_YEAR = 2004
TAG_SPARSE_FIXTURE_GENRE = "Fixture Progressive"


def _tag_sparse_fixture_tracks(label: str, frequency_base: int) -> tuple[dict[str, object], ...]:
    return tuple(
        {
            "filename": f"{track_number:02d} - {label} Track {track_number}.mp3",
            "title": f"{label} Track {track_number}",
            "frequency_hz": frequency_base + (track_number * 10),
        }
        for track_number in range(1, 19)
    )


TAG_SPARSE_ALBUM_FIXTURE_TRACKS = _tag_sparse_fixture_tracks("Sparse Album", 420)
TAG_SPARSE_TITLE_FIXTURE_TRACKS = _tag_sparse_fixture_tracks("Sparse Title", 440)
TAG_SPARSE_GENRE_FIXTURE_TRACKS = _tag_sparse_fixture_tracks("Sparse Genre", 460)
TAG_SPARSE_YEAR_FIXTURE_TRACKS = _tag_sparse_fixture_tracks("Sparse Year", 480)
TAG_SPARSE_FIXTURES = (
    (
        TAG_SPARSE_ALBUM_FIXTURE_ALBUM,
        TAG_SPARSE_ALBUM_FIXTURE_TRACKS,
        TAG_SPARSE_ALBUM_FIXTURE_FILE_YEAR,
    ),
    (
        TAG_SPARSE_TITLE_FIXTURE_ALBUM,
        TAG_SPARSE_TITLE_FIXTURE_TRACKS,
        TAG_SPARSE_TITLE_FIXTURE_YEAR,
    ),
    (
        TAG_SPARSE_GENRE_FIXTURE_ALBUM,
        TAG_SPARSE_GENRE_FIXTURE_TRACKS,
        TAG_SPARSE_GENRE_FIXTURE_YEAR,
    ),
    (
        TAG_SPARSE_YEAR_FIXTURE_ALBUM,
        TAG_SPARSE_YEAR_FIXTURE_TRACKS,
        TAG_SPARSE_YEAR_FIXTURE_YEAR,
    ),
)
TRACK_ORDER_FIXTURE_ALBUM = "Natural Filename Order Fixture"
TRACK_ORDER_FIXTURE_YEAR = 2026
TRACK_ORDER_FIXTURE_TRACKS = (
    {"filename": "02 - Numeric Two.mp3", "title": "Numeric Two"},
    {"filename": "03 - Numeric Three.mp3", "title": "Numeric Three"},
    {"filename": "10 - Numeric Ten.mp3", "title": "Numeric Ten"},
    {"filename": "Alpha.mp3", "title": "Alpha"},
    {"filename": "Beta.mp3", "title": "Beta"},
)
TRACK_ORDER_FIXTURE_TRACK_COUNT = len(TRACK_ORDER_FIXTURE_TRACKS)
TRACK_ORDER_FIXTURE_ALBUM_INDEX = 4 + len(TAG_SPARSE_FIXTURES)
TRACK_ORDER_FIXTURE_BALANCE_ALBUM_INDEX = TRACK_ORDER_FIXTURE_ALBUM_INDEX + 1
TAG_AUTO_NUMBER_FIXTURE_ALBUM_INDEX = TRACK_ORDER_FIXTURE_BALANCE_ALBUM_INDEX + 1
PLAYBACK_START_ARTIST = "Playback Start Signals"
PLAYBACK_START_ALBUM = "Length And Repetition"
PLAYBACK_START_YEAR = 2026
PLAYBACK_START_BITRATE_KBPS = 128
COVER_MATCHING_ARTIST = "Metallica"
COVER_MATCHING_ALBUM = "Kill 'Em All"
COVER_MATCHING_YEAR = 1983
REUSED_FIXTURE09_ARTIST = "Mastodon"
REUSED_FIXTURE09_ALBUM = "Crack The Skye"
REUSED_FIXTURE09_YEAR = 2009
COMPILATION_FAMILY_SOURCE_ARTIST = "Compilation Signal Lead"
COMPILATION_FAMILY_ALBUM = "Compilation Cross-Credits"
COMPILATION_FAMILY_MEMBERS = (
    "Compilation Signal Lead",
    "Compilation Signal Guest",
)
CONTROL_FAMILY_SOURCE_ARTIST = "Control Signal Lead"
CONTROL_FAMILY_ALBUM = "Non-Compilation Cross-Credits"
CONTROL_FAMILY_MEMBERS = (
    "Control Signal Lead",
    "Control Signal Partner",
)
SOUNDTRACK_FAMILY_SOURCE_ARTIST = "Sia"
SOUNDTRACK_FAMILY_ALBUM = "Structured Soundtrack Cross-Credits"
SOUNDTRACK_FAMILY_MEMBERS = (
    "Sia",
    "Soundtrack Signal Guest",
)
ARTIST_FAMILY_SOLO_ALBUMS = {
    "Compilation Signal Lead": "Compilation Lead Solo",
    "Compilation Signal Guest": "Compilation Guest Solo",
    "Control Signal Lead": "Control Lead Solo",
    "Control Signal Partner": "Control Partner Solo",
    "Sia": "Sia Soundtrack Solo",
    "Soundtrack Signal Guest": "Soundtrack Guest Solo",
}
ARTIST_FAMILY_FIXTURE_YEAR = 2026


def _playback_start_track_fixture(
    track_number: int,
    title: str,
    duration_seconds: int,
    frequency_hz: int,
    role: str,
) -> dict[str, object]:
    return {
        "filename": f"{track_number:02d} - {title}.mp3",
        "title": title,
        "duration_seconds": duration_seconds,
        "frequency_hz": frequency_hz,
        "role": role,
    }


PLAYBACK_START_TRACK_FIXTURES = (
    _playback_start_track_fixture(1, "Long Cold Signal", 300, 220, "measured-long"),
    _playback_start_track_fixture(2, "Eager Neighbour 01", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(3, "Short Cold Signal", 15, 440, "measured-short"),
    _playback_start_track_fixture(4, "Eager Neighbour 02", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(5, "Medium Cold Signal 01", 60, 330, "measured-medium"),
    _playback_start_track_fixture(6, "Eager Neighbour 03", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(7, "Medium Cold Signal 02", 60, 330, "measured-medium"),
    _playback_start_track_fixture(8, "Eager Neighbour 04", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(9, "Medium Cold Signal 03", 60, 330, "measured-medium"),
    _playback_start_track_fixture(10, "Eager Neighbour 05", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(11, "Medium Cold Signal 04", 60, 330, "measured-medium"),
    _playback_start_track_fixture(12, "Eager Neighbour 06", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(13, "Medium Cold Signal 05", 60, 330, "measured-medium"),
    _playback_start_track_fixture(14, "Eager Neighbour 07", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(15, "Medium Cold Signal 06", 60, 330, "measured-medium"),
    _playback_start_track_fixture(16, "Eager Neighbour 08", 60, 330, "eager-neighbour"),
    _playback_start_track_fixture(17, "Medium Cold Signal 07", 60, 330, "measured-medium"),
    _playback_start_track_fixture(18, "Eager Neighbour 09", 60, 330, "eager-neighbour"),
)
GAPLESS_PLAYBACK_ARTIST = "Gapless Playback Signals"
GAPLESS_PLAYBACK_ALBUM = "Deterministic Boundaries"
GAPLESS_BOUNDARY_WINDOW_FRAMES = 64
GAPLESS_PLAYBACK_TRACK_FIXTURES = (
    {"filename": "01 - Positive Boundary.flac", "title": "Positive Boundary", "duration_seconds": 2.0, "kind": "boundary-outgoing", "sample": 0.25},
    {"filename": "02 - Negative Boundary.flac", "title": "Negative Boundary", "duration_seconds": 2.0, "kind": "boundary-incoming", "sample": -0.25},
    {"filename": "03 - Very Short Signal.flac", "title": "Very Short Signal", "duration_seconds": 0.08, "kind": "very-short", "sample": 0.125},
    {"filename": "04 - VBR Encoded Signal.mp3", "title": "VBR Encoded Signal", "duration_seconds": 4.0, "kind": "vbr", "frequency_hz": 523},
    {"filename": "05 - Long Lossless Signal.flac", "title": "Long Lossless Signal", "duration_seconds": 360.0, "kind": "long", "sample": 0.0625},
    {"filename": "06 - Near End Seek Signal.flac", "title": "Near End Seek Signal", "duration_seconds": 4.0, "kind": "near-end-seek", "before_seek_sample": 0.125, "after_seek_sample": -0.125, "seek_transition_seconds": 3.0},
    {"filename": "07 - Near End Successor.flac", "title": "Near End Successor", "duration_seconds": 4.0, "kind": "near-end-successor", "sample": 0.1875},
    {"filename": "08 - Encoded Chain A.mp3", "title": "Encoded Chain A", "duration_seconds": 6.0, "kind": "encoded-chain-a", "sample": 0.09375},
    {"filename": "09 - Encoded Chain B.mp3", "title": "Encoded Chain B", "duration_seconds": 6.0, "kind": "encoded-chain-b", "sample": -0.15625},
    {"filename": "10 - Encoded Chain C.mp3", "title": "Encoded Chain C", "duration_seconds": 6.0, "kind": "encoded-chain-c", "sample": 0.21875},
    # No LAME/Xing tag, so the server cannot trim them and their decoder padding reaches the browser.
    {"filename": "11 - Untagged Chain A.mp3", "title": "Untagged Chain A", "duration_seconds": 6.0, "kind": "untagged-chain-a", "sample": 0.09375},
    {"filename": "12 - Untagged Chain B.mp3", "title": "Untagged Chain B", "duration_seconds": 6.0, "kind": "untagged-chain-b", "sample": -0.15625},
)
# The fake cover provider's mode when the fixture starts, and after each case's reset.
COVER_LOOKUP_START_MODE = "no-results"
LASTFM_FAKE_API_KEY = "album-haven-e2e-api-key"
LASTFM_FAKE_API_SECRET = "album-haven-e2e-api-secret"
LASTFM_FAKE_USERNAME = "fixture_listener"
LASTFM_FAKE_PASSWORD = "fixture-password"
LASTFM_FAKE_SESSION_KEY = "album-haven-e2e-session-key"
LASTFM_FAKE_TOTAL_SCROBBLES = 12_000
LASTFM_SCROBBLE_ARTIST = "Album Haven Last.fm Fixture"
LASTFM_SCROBBLE_ALBUM = "Signed Scrobble Journey"
LASTFM_SCROBBLE_TRACK = "Fake Loop Source"
LASTFM_SCROBBLE_YEAR = 2026
# Last.fm never scrobbles a track of 30 s or less, so the album's later tracks outlast the 14 s
# loop source its first track keeps for the loop cases.
LASTFM_SCROBBLE_JOURNEY_TRACK_SECONDS = 32
TRANSATLANTIC_ARTIST = "Transatlantic"
TRANSATLANTIC_NEAL_ALBUM = "The Transatlantic Demos"
NEAL_SCOPE_TRACK_TITLE = "Family Scope Beacon"
NEAL_MORSE_FAMILY_ARTISTS = (
    JOSEPH_ARTIST,
    "The Neal Morse Band",
    "Neal Morse & The Resonance",
)
COVER_LOOKUP_CONJUNCTION_ARTIST = "Neal Morse & The Resonance"
COVER_LOOKUP_CONJUNCTION_ALBUM = "Cover Lookup Conjunction"
COVER_LOOKUP_CONJUNCTION_YEAR = 2006
FLOWER_KINGS_FAMILY_ARTISTS = (
    "The Flower Kings",
    "Agents Of Mercy",
    "Roine Stolt",
)
SEARCH_FAMILY_ARTISTS = (
    *NEAL_MORSE_FAMILY_ARTISTS,
    *FLOWER_KINGS_FAMILY_ARTISTS,
)
MORSE_ALIAS_FIXTURES = {
    "Morse Portnoy George": ("Cover to Cover", 2006),
    "Morse, Portnoy & George": ("Cover 2 Cover", 2012),
}
EMPTY_KEY_ARTIST_FIXTURES = {
    "東京事変": ("Tokyo Signal", 2007),
    "Борис": ("Boris Signal", 2008),
    "!!!": ("Three Bangs", 2009),
    "***": ("Three Stars", 2010),
}
WHITESPACE_FAMILY_FIXTURES = {
    "Signal  Family Lead": ("Double Space Signal", 2011),
    "Signal Family Relative": ("Relative Signal", 2012),
}
SNOW_WHITE_RAW_ARTIST = (
    "Frank Churchill / Leigh Harline / Larry Morey / Frank Churchill / Larry Morey"
)
SNOW_WHITE_DISPLAY_ARTIST = "Frank Churchill / Leigh Harline / Larry Morey"
SNOW_WHITE_TRACK_ARTISTS = (
    SNOW_WHITE_DISPLAY_ARTIST,
    "Frank Churchill / Larry Morey",
)
SNOW_WHITE_ALBUM = "Snow White And The Seven Dwarfs"
SNOW_WHITE_YEAR = 1937
ALIAS_PARITY_ARTIST_FIXTURES = {
    **MORSE_ALIAS_FIXTURES,
    **EMPTY_KEY_ARTIST_FIXTURES,
    **WHITESPACE_FAMILY_FIXTURES,
    "Onségen Ensemble": ("Awalaï", 2016),
    SNOW_WHITE_RAW_ARTIST: (SNOW_WHITE_ALBUM, SNOW_WHITE_YEAR),
}
_NAME_RNG = random.Random(os.urandom(16))
_ARTIST_PREFIXES = (
    "Amber", "Atlas", "Cinder", "Copper", "Echo", "Glass", "Harbor", "Ivory",
    "Juniper", "Lumen", "Marble", "Neon",
)
_ARTIST_SUFFIXES = (
    "Arcade", "Bloom", "Carousel", "Comet", "District", "Embers", "Harbor", "Heights",
    "Meadow", "Parade", "Signal", "Velvet",
)
_ALBUM_PREFIXES = (
    "Afterglow", "Blue Room", "City Static", "Drift Signal", "Golden Current",
    "Midnight Diagram", "Parallel Echo", "Quiet Satellites", "Silver Transit",
    "Soft Voltage", "Tidal Memory", "Velvet Weather",
)
_ALBUM_SUFFIXES = (
    "Edition", "Fragments", "Mirrors", "Motion", "Notebook", "Outline", "Patterns",
    "Season", "Sessions", "Shapes", "Stories", "Transfer",
)
_REQUIRED_POSTGRES_SEAMS = (
    "library_browse",
    "scan_cache",
    "library_roots",
    "saved_loops",
    "cover_lookup_tasks",
    "listen_history",
)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from music_app.services.metadata import FILE_METADATA_SCHEMA_VERSION  # noqa: E402
from tests.e2e.support.isolatedPostgres import (  # noqa: E402
    ISOLATED_APP_SESSION_PREFIX,
    IsolatedDatabaseOwnershipLock,
    configure_performance_auth_environment,
    end_sessions_of_exited_isolated_apps,
    prepare_isolated_database,
    provision_performance_auth_owner,
    reset_application_tables,
    resolve_isolated_database_urls,
)
from tests.e2e.support.privateFixtureData import (  # noqa: E402
    resolve_approved_cover_by_sha256,
)


def load_fixture_config() -> dict[str, int]:
    return json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))


def load_real_cover_manifest() -> dict[str, Any]:
    return json.loads(APPROVED_COVER_METADATA_PATH.read_text(encoding="utf-8"))


def resolve_manifest_cover_path(cover: dict[str, Any]) -> Path:
    expected_hash = str(cover.get("sha256") or "").strip()
    if not expected_hash:
        raise RuntimeError("Approved cover metadata requires sha256.")
    return resolve_approved_cover_by_sha256(expected_hash)


def _format_duration(seconds: int) -> str:
    minutes, remaining = divmod(seconds, 60)
    return f"{minutes}:{remaining:02d}"


def _artist_name(artist_index: int) -> str:
    return (
        f"{_ARTIST_PREFIXES[artist_index % len(_ARTIST_PREFIXES)]} "
        f"{_NAME_RNG.choice(_ARTIST_SUFFIXES)} {artist_index + 1:03d}"
    )


def _album_name(album_index: int) -> str:
    return (
        f"{_NAME_RNG.choice(_ALBUM_PREFIXES)} "
        f"{_ALBUM_SUFFIXES[album_index % len(_ALBUM_SUFFIXES)]} {album_index + 1:02d}"
    )


def _resolve_ffmpeg_executable() -> str | None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    try:
        import imageio_ffmpeg
    except ImportError:
        return None
    try:
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def ensure_playable_loop_source(path: Path, *, duration_seconds: int = 14) -> None:
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _resolve_ffmpeg_executable()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to generate the isolated E2E loop source.")
    result = subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
            f"anoisesrc=color=white:amplitude=0.08:duration={duration_seconds}:sample_rate=44100:seed=41",
            "-f", "lavfi", "-i",
            f"anoisesrc=color=white:amplitude=0.08:duration={duration_seconds}:sample_rate=44100:seed=97",
            "-filter_complex", "[0:a][1:a]amerge=inputs=2[stereo]",
            "-map", "[stereo]", "-ac", "2",
            "-codec:a", "libmp3lame", "-q:a", "4", str(path),
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=_NO_WINDOW_CREATION_FLAGS,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "ffmpeg failed to generate E2E audio.")


def _contained_fixture_destination(library_root: Path, destination: Path) -> Path:
    resolved_root = library_root.resolve(strict=False)
    resolved_destination = destination.resolve(strict=False)
    try:
        resolved_destination.relative_to(resolved_root)
    except ValueError as exc:
        raise RuntimeError(
            f"Generated media destination escaped isolated library root: {resolved_destination}"
        ) from exc
    return resolved_destination


def generate_rarity_fixture_audio(
    library_root: Path,
    destination: Path,
    *,
    frequency_hz: int,
) -> Path:
    resolved_destination = _contained_fixture_destination(library_root, destination)
    resolved_destination.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _resolve_ffmpeg_executable()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to generate the isolated rarity fixture.")
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"sine=frequency={int(frequency_hz)}:duration=4:sample_rate=44100",
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "4",
            str(resolved_destination),
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=_NO_WINDOW_CREATION_FLAGS,
    )
    if result.returncode != 0:
        raise RuntimeError(
            result.stderr.strip() or "ffmpeg failed to generate isolated rarity audio."
        )
    if not resolved_destination.is_file():
        raise RuntimeError(
            f"ffmpeg did not create the isolated rarity track: {resolved_destination}"
        )
    return resolved_destination


def _write_tag_edit_fixture_id3_tags(
    library_root: Path,
    destination: Path,
    *,
    artist: str,
    album: str,
    year: int | None,
    title: str,
    track_number: int,
    track_total: int,
    genre: str = "",
) -> Path:
    from mutagen.id3 import (
        ID3,
        ID3NoHeaderError,
        TALB,
        TCON,
        TDRC,
        TIT2,
        TPE1,
        TPE2,
        TPOS,
        TRCK,
    )

    resolved_destination = _contained_fixture_destination(library_root, destination)
    try:
        tags = ID3(resolved_destination)
    except ID3NoHeaderError:
        tags = ID3()
    for frame_id in ("TALB", "TCON", "TDRC", "TIT2", "TPE1", "TPE2", "TPOS", "TRCK", "TXXX"):
        tags.delall(frame_id)
    tags.add(TPE1(encoding=3, text=[artist]))
    tags.add(TPE2(encoding=3, text=[artist]))
    tags.add(TALB(encoding=3, text=[album]))
    tags.add(TIT2(encoding=3, text=[str(title)]))
    tags.add(TRCK(encoding=3, text=[f"{int(track_number)}/{int(track_total)}"]))
    tags.add(TPOS(encoding=3, text=["1/1"]))
    if year is not None:
        tags.add(TDRC(encoding=3, text=[str(year)]))
    if genre:
        tags.add(TCON(encoding=3, text=[genre]))
    tags.save(resolved_destination)
    return resolved_destination


def write_rarity_fixture_id3_tags(
    library_root: Path,
    destination: Path,
    *,
    title: str,
    track_number: int,
) -> Path:
    return _write_tag_edit_fixture_id3_tags(
        library_root,
        destination,
        artist=RARITY_FIXTURE_ARTIST,
        album=RARITY_FIXTURE_ALBUM,
        year=RARITY_FIXTURE_YEAR,
        title=title,
        track_number=track_number,
        track_total=len(RARITY_FIXTURE_TRACKS),
    )


def materialize_rarity_fixture_tracks(
    library_root: Path,
    file_cache: dict[str, dict[str, object]],
) -> None:
    album_dir = library_root / RARITY_FIXTURE_ARTIST / RARITY_FIXTURE_ALBUM
    for track_number, track in enumerate(RARITY_FIXTURE_TRACKS, start=1):
        destination = _contained_fixture_destination(
            library_root,
            album_dir / str(track["filename"]),
        )
        metadata = file_cache.get(str(destination))
        if metadata is None:
            raise RuntimeError(
                f"The isolated rarity track is missing from the pre-start inventory: {destination}"
            )
        generate_rarity_fixture_audio(
            library_root,
            destination,
            frequency_hz=int(track["frequency_hz"]),
        )
        write_rarity_fixture_id3_tags(
            library_root,
            destination,
            title=str(track["title"]),
            track_number=int(track.get("track_number") or track_number),
        )

    for fixture_album, fixture_tracks, fixture_year in (
        (TAG_RENAME_FIXTURE_ALBUM, TAG_RENAME_FIXTURE_TRACKS, TAG_RENAME_FIXTURE_YEAR),
        (
            TAG_AUTO_NUMBER_FIXTURE_ALBUM,
            TAG_AUTO_NUMBER_FIXTURE_TRACKS,
            TAG_AUTO_NUMBER_FIXTURE_YEAR,
        ),
        (TAG_BACKDROP_FIXTURE_ALBUM, TAG_BACKDROP_FIXTURE_TRACKS, TAG_BACKDROP_FIXTURE_YEAR),
        (TAG_SPLIT_FIXTURE_ALBUM, TAG_SPLIT_FIXTURE_TRACKS, TAG_RENAME_FIXTURE_YEAR),
        *TAG_SPARSE_FIXTURES,
    ):
        fixture_album_dir = library_root / TAG_RENAME_FIXTURE_ARTIST / fixture_album
        generated_source: Path | None = None
        for track_number, track in enumerate(fixture_tracks, start=1):
            destination = _contained_fixture_destination(
                library_root,
                fixture_album_dir / str(track["filename"]),
            )
            metadata = file_cache.get(str(destination))
            if metadata is None:
                raise RuntimeError(
                    "The isolated album-tag fixture track is missing from the pre-start "
                    f"inventory: {destination}"
                )
            if generated_source is None:
                generated_source = generate_rarity_fixture_audio(
                    library_root,
                    destination,
                    frequency_hz=int(track["frequency_hz"]),
                )
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(generated_source, destination)
            _write_tag_edit_fixture_id3_tags(
                library_root,
                destination,
                artist=TAG_RENAME_FIXTURE_ARTIST,
                album=fixture_album,
                year=fixture_year,
                title=str(track["title"]),
                track_number=track_number,
                track_total=len(fixture_tracks),
                genre=TAG_SPARSE_FIXTURE_GENRE if fixture_album.startswith("Sparse ") else "",
            )

    for fixture_album, fixture_tracks, fixture_year, frequency_hz in (
        (
            DDT_STUDIO_RECORDS_FIXTURE_ALBUM,
            DDT_STUDIO_RECORDS_FIXTURE_TRACKS,
            DDT_STUDIO_RECORDS_FIXTURE_YEAR,
            520,
        ),
        (
            DDT_REMIXES_FIXTURE_ALBUM,
            DDT_REMIXES_FIXTURE_TRACKS,
            DDT_REMIXES_FIXTURE_YEAR,
            540,
        ),
    ):
        fixture_album_dir = (
            library_root / DDT_STUDIO_RECORDS_FIXTURE_ARTIST / fixture_album
        )
        generated_source: Path | None = None
        for track_number, track in enumerate(fixture_tracks, start=1):
            destination = _contained_fixture_destination(
                library_root,
                fixture_album_dir / str(track["filename"]),
            )
            metadata = file_cache.get(str(destination))
            if metadata is None:
                raise RuntimeError(
                    "The isolated DDT renderer track is missing from the pre-start "
                    f"inventory: {destination}"
                )
            if generated_source is None:
                generated_source = generate_rarity_fixture_audio(
                    library_root,
                    destination,
                    frequency_hz=frequency_hz,
                )
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(generated_source, destination)
            _write_tag_edit_fixture_id3_tags(
                library_root,
                destination,
                artist=DDT_STUDIO_RECORDS_FIXTURE_ARTIST,
                album=fixture_album,
                year=(
                    DDT_STUDIO_RECORDS_TOUCHED_TRACK_YEAR
                    if (
                        fixture_album == DDT_STUDIO_RECORDS_FIXTURE_ALBUM
                        and track_number in DDT_STUDIO_RECORDS_TOUCHED_TRACK_NUMBERS
                    )
                    else None
                    if (
                        fixture_album == DDT_STUDIO_RECORDS_FIXTURE_ALBUM
                        and track_number in DDT_STUDIO_RECORDS_YEARLESS_TRACK_NUMBERS
                    )
                    else fixture_year
                ),
                title=str(track["title"]),
                track_number=track_number,
                track_total=len(fixture_tracks),
            )


def generate_playback_start_fixture_audio(
    library_root: Path,
    destination: Path,
    *,
    duration_seconds: int,
    frequency_hz: int,
) -> Path:
    resolved_destination = _contained_fixture_destination(library_root, destination)
    resolved_destination.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg = _resolve_ffmpeg_executable()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to generate the isolated playback-start fixture.")
    result = subprocess.run(
        [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            (
                f"sine=frequency={int(frequency_hz)}:duration={int(duration_seconds)}:"
                "sample_rate=44100"
            ),
            "-ac",
            "2",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            f"{PLAYBACK_START_BITRATE_KBPS}k",
            "-write_xing",
            "0",
            str(resolved_destination),
        ],
        capture_output=True,
        text=True,
        check=False,
        creationflags=_NO_WINDOW_CREATION_FLAGS,
    )
    if result.returncode != 0:
        raise RuntimeError(
            result.stderr.strip()
            or "ffmpeg failed to generate the isolated playback-start fixture."
        )
    if not resolved_destination.is_file():
        raise RuntimeError(
            f"ffmpeg did not create the isolated playback-start track: {resolved_destination}"
        )
    return resolved_destination


def generate_gapless_playback_fixture_audio(media_root: Path) -> dict[str, object]:
    """Generate deterministic real-media inputs and their external test oracle."""
    ffmpeg = _resolve_ffmpeg_executable()
    if not ffmpeg:
        raise RuntimeError("ffmpeg is required to generate the isolated gapless fixture.")
    album_dir = media_root / GAPLESS_PLAYBACK_ARTIST / GAPLESS_PLAYBACK_ALBUM
    album_dir.mkdir(parents=True, exist_ok=True)
    tracks: list[dict[str, object]] = []
    for fixture in GAPLESS_PLAYBACK_TRACK_FIXTURES:
        destination = _contained_fixture_destination(
            media_root,
            album_dir / str(fixture["filename"]),
        )
        duration_seconds = float(fixture["duration_seconds"])
        if fixture["kind"] == "vbr":
            source = (
                f"sine=frequency={int(fixture['frequency_hz'])}:"
                f"duration={duration_seconds}:sample_rate=48000"
            )
            codec_args = ["-codec:a", "libmp3lame", "-q:a", "4"]
        elif str(fixture["kind"]).startswith(("encoded-chain-", "untagged-chain-")):
            sample = float(fixture["sample"])
            source = f"aevalsrc={sample}|{sample}:d={duration_seconds}:s=48000"
            codec_args = ["-codec:a", "libmp3lame", "-q:a", "4"]
            if str(fixture["kind"]).startswith("untagged-chain-"):
                codec_args += ["-write_xing", "0"]
        elif fixture["kind"] == "near-end-seek":
            before_seek_sample = float(fixture["before_seek_sample"])
            after_seek_sample = float(fixture["after_seek_sample"])
            transition_seconds = float(fixture["seek_transition_seconds"])
            expression = (
                f"if(lt(t\\,{transition_seconds})\\,{before_seek_sample}\\,{after_seek_sample})"
            )
            source = f"aevalsrc={expression}|{expression}:d={duration_seconds}:s=48000"
            codec_args = ["-codec:a", "flac"]
        else:
            sample = float(fixture["sample"])
            source = (
                f"aevalsrc={sample}|{sample}:d={duration_seconds}:s=48000"
            )
            codec_args = ["-codec:a", "flac"]
        result = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                source,
                "-ac",
                "2",
                *codec_args,
                str(destination),
            ],
            capture_output=True,
            text=True,
            check=False,
            creationflags=_NO_WINDOW_CREATION_FLAGS,
        )
        if result.returncode != 0 or not destination.is_file():
            raise RuntimeError(
                result.stderr.strip()
                or f"ffmpeg failed to generate isolated gapless track: {destination}"
            )
        track_metadata: dict[str, object] = {
            "kind": str(fixture["kind"]),
            "title": str(fixture["title"]),
            "path": str(destination.resolve(strict=False)),
            "durationSeconds": duration_seconds,
            "sampleRate": 48_000,
        }
        if "sample" in fixture:
            track_metadata["expectedSampleSign"] = 1 if float(fixture["sample"]) > 0 else -1
        if fixture["kind"] in {"boundary-outgoing", "boundary-incoming"}:
            decoded = subprocess.run(
                [
                    ffmpeg,
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(destination),
                    "-f",
                    "f32le",
                    "-acodec",
                    "pcm_f32le",
                    "-ac",
                    "2",
                    "-ar",
                    "48000",
                    "pipe:1",
                ],
                capture_output=True,
                check=False,
                creationflags=_NO_WINDOW_CREATION_FLAGS,
            )
            if decoded.returncode != 0 or len(decoded.stdout) < GAPLESS_BOUNDARY_WINDOW_FRAMES * 8:
                raise RuntimeError(
                    decoded.stderr.decode("utf-8", errors="replace").strip()
                    or f"ffmpeg did not decode the gapless reference window: {destination}"
                )
            frames = list(struct.iter_unpack("<ff", decoded.stdout))
            window = (
                frames[-GAPLESS_BOUNDARY_WINDOW_FRAMES:]
                if fixture["kind"] == "boundary-outgoing"
                else frames[:GAPLESS_BOUNDARY_WINDOW_FRAMES]
            )
            track_metadata["expectedBoundarySamples"] = {
                "left": [float(left) for left, _right in window],
                "right": [float(right) for _left, right in window],
            }
        if fixture["kind"] == "near-end-seek":
            track_metadata["expectedSeekCapture"] = {
                "outgoing": float(fixture["before_seek_sample"]),
                "incoming": float(fixture["after_seek_sample"]),
                "tolerance": 1 / 32768,
            }
        tracks.append(track_metadata)
    return {
        "artist": GAPLESS_PLAYBACK_ARTIST,
        "album": GAPLESS_PLAYBACK_ALBUM,
        "boundaryWindowFrames": GAPLESS_BOUNDARY_WINDOW_FRAMES,
        "tracks": tracks,
    }


def register_gapless_playback_fixture(
    file_cache: dict[str, dict[str, object]],
    fixture: dict[str, object],
) -> None:
    template = dict(
        next(
            iter(file_cache.values()),
            {
                "path": "",
                "mtime": 0.0,
                "size": 0,
                "album": "",
                "album_artist": "",
                "artist": "",
                "title": "",
                "track_number": None,
                "disc_number": None,
                "disc_number_raw": None,
                "duration_seconds": 0,
                "duration_display": _format_duration(0),
                "cover_path": None,
                "cover_revision": None,
                "local_cover_width": None,
                "local_cover_height": None,
                "cover_selection_origin": None,
                "remote_cover_url": None,
                "remote_cover_thumbnail_url": None,
                "remote_cover_source": None,
                "remote_cover_source_label": None,
                "remote_cover_album_url": None,
                "remote_cover_width": None,
                "remote_cover_height": None,
                "year": None,
                "release_date": None,
                "genre": None,
                "edition": None,
                "album_rating": None,
                "library_root_id": "isolated-e2e-root",
                "library_root_category": "main_library",
                "exception_type": None,
                # A fresh read of these untagged files reports no compilation tag.
                "compilation_tag": None,
                "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
                "comment": "",
            },
        )
    )
    for track_number, track in enumerate(list(fixture["tracks"]), start=1):
        track_path = _absolute_fixture_path(Path(str(track["path"])))
        track_stat = track_path.stat()
        duration_seconds = float(track["durationSeconds"])
        persisted_duration_seconds = int(duration_seconds)
        metadata = dict(template)
        metadata.update(
            {
                "path": str(track_path),
                "mtime": track_stat.st_mtime,
                "size": track_stat.st_size,
                "album": GAPLESS_PLAYBACK_ALBUM,
                "album_artist": GAPLESS_PLAYBACK_ARTIST,
                "artist": GAPLESS_PLAYBACK_ARTIST,
                "title": str(track["title"]),
                "track_number": track_number,
                "disc_number": 1,
                "disc_number_raw": "1",
                "duration_seconds": persisted_duration_seconds,
                "duration_display": _format_duration(persisted_duration_seconds),
                "cover_path": None,
                "cover_revision": None,
                "comment": f"gapless-fixture kind={track['kind']}",
                "gapless_fixture": {
                    "kind": track["kind"],
                    "expected_boundary_samples": track.get("expectedBoundarySamples"),
                    "sample_rate": track["sampleRate"],
                },
            }
        )
        file_cache[str(track_path)] = metadata


def materialize_playback_start_fixture_tracks(
    library_root: Path,
    file_cache: dict[str, dict[str, object]],
) -> None:
    album_dir = library_root / PLAYBACK_START_ARTIST / PLAYBACK_START_ALBUM
    medium_source: Path | None = None
    for track in PLAYBACK_START_TRACK_FIXTURES:
        destination = _contained_fixture_destination(
            library_root,
            album_dir / str(track["filename"]),
        )
        metadata = file_cache.get(str(destination))
        if metadata is None:
            raise RuntimeError(
                "The isolated playback-start track is missing from the pre-start inventory: "
                f"{destination}"
            )
        duration_seconds = int(track["duration_seconds"])
        if duration_seconds == 60 and medium_source is not None:
            shutil.copy2(medium_source, destination)
            generated_path = destination
        else:
            generated_path = generate_playback_start_fixture_audio(
                library_root,
                destination,
                duration_seconds=duration_seconds,
                frequency_hz=int(track["frequency_hz"]),
            )
            if duration_seconds == 60:
                medium_source = generated_path
        generated_stat = generated_path.stat()
        metadata["mtime"] = generated_stat.st_mtime
        metadata["size"] = generated_stat.st_size


def stage_real_cover_pool(
    config: dict[str, int],
    library_root: Path,
    *,
    reuse_existing: bool = False,
) -> list[dict[str, Any]]:
    manifest_covers = list(load_real_cover_manifest().get("covers") or [])
    if not manifest_covers:
        raise RuntimeError(f"No staged covers are listed in {APPROVED_COVER_METADATA_PATH}.")
    requested_count = int(config.get("approvedCoverPoolSize") or len(manifest_covers))
    staged_dir = library_root / "_e2e_cover_pool"
    staged_dir.mkdir(parents=True, exist_ok=True)
    staged_specs: list[dict[str, Any]] = []
    for cover in manifest_covers[: min(requested_count, len(manifest_covers))]:
        if reuse_existing:
            destination_path = staged_dir / (
                f"{str(cover.get('assetId') or '').strip()}"
                f"{str(cover.get('extension') or '').strip()}"
            )
            if not destination_path.is_file():
                raise RuntimeError(
                    f"Restart reuse requires the staged cover file: {destination_path}"
                )
        else:
            source_path = resolve_manifest_cover_path(cover)
            destination_path = staged_dir / (
                f"{str(cover.get('assetId') or '').strip()}"
                f"{str(cover.get('extension') or source_path.suffix).strip().lower()}"
            )
            shutil.copy2(source_path, destination_path)
        staged_specs.append(
            {
                **cover,
                "cover_id": destination_path.stem,
                "artist": str(cover.get("artist") or "").strip(),
                "album": str(cover.get("album") or "").strip(),
                "year": int(cover.get("year") or 0) or None,
                "staged_path": str(destination_path),
            }
        )
    non_square_specs = [
        spec
        for spec in staged_specs
        if abs(int(spec.get("width") or 0) - int(spec.get("height") or 0))
        / max(int(spec.get("width") or 0), int(spec.get("height") or 0), 1)
        > 0.18
    ]
    if not non_square_specs:
        raise RuntimeError("The isolated E2E cover pool requires non-square other art.")
    for index, spec in enumerate(staged_specs):
        other_art_offset = index % len(non_square_specs)
        ordered_other_art = (
            non_square_specs[other_art_offset:] + non_square_specs[:other_art_offset]
        )
        other_art = next(
            (
                candidate
                for candidate in ordered_other_art
                if candidate["cover_id"] != spec["cover_id"]
            ),
            None,
        )
        if other_art is None:
            raise RuntimeError("The isolated E2E cover pool requires distinct other art.")
        spec["other_art_cover_id"] = other_art["cover_id"]
        spec["other_art_staged_path"] = other_art["staged_path"]
        spec["other_art_width"] = other_art.get("width")
        spec["other_art_height"] = other_art.get("height")
    return staged_specs


def _materialize_album_image(source_path: Path, destination_path: Path) -> Path:
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists():
        return destination_path.resolve(strict=False)
    try:
        os.link(source_path, destination_path)
    except OSError:
        shutil.copy2(source_path, destination_path)
    return destination_path.resolve(strict=False)


def _materialize_independent_album_image(source_path: Path, destination_path: Path) -> Path:
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    if destination_path.exists():
        return destination_path.resolve(strict=False)
    shutil.copy2(source_path, destination_path)
    return destination_path.resolve(strict=False)


def materialize_album_art(album_dir: Path, cover: dict[str, Any]) -> tuple[Path, Path]:
    active_cover = _materialize_independent_album_image(
        Path(str(cover["staged_path"])),
        album_dir / "cover.jpg",
    )
    other_art_source = Path(str(cover.get("other_art_staged_path") or ""))
    if not other_art_source.is_file() or other_art_source == Path(str(cover["staged_path"])):
        raise RuntimeError("Each isolated E2E album requires distinct staged other art.")
    other_art = _materialize_independent_album_image(
        other_art_source,
        album_dir / "booklet-other-art.jpg",
    )
    return active_cover, other_art


def materialize_cover_lookup_album_art(
    album_dir: Path,
    cover_specs: list[dict[str, Any]],
) -> Path:
    if len(cover_specs) < 2:
        raise RuntimeError("The cover-lookup fixture requires two distinct square cover sources.")
    front_source = Path(str(cover_specs[0].get("staged_path") or ""))
    disc_source = Path(str(cover_specs[1].get("staged_path") or ""))
    back_source = Path(str(cover_specs[0].get("other_art_staged_path") or ""))
    sources = (front_source, disc_source, back_source)
    if any(not source.is_file() for source in sources):
        raise RuntimeError("The cover-lookup fixture requires staged front, disc, and back art.")
    source_hashes = {hashlib.sha256(source.read_bytes()).hexdigest() for source in sources}
    if len(source_hashes) != len(sources):
        raise RuntimeError("The cover-lookup fixture art must have distinct bytes.")

    active_cover = _materialize_independent_album_image(
        front_source,
        album_dir / "cover.jpg",
    )
    _materialize_independent_album_image(
        back_source,
        album_dir / "album-haven-preview.jpg",
    )
    _materialize_independent_album_image(
        disc_source,
        album_dir / "Art" / "Back.jpg",
    )
    from PIL import Image, ImageOps

    try:
        with Image.open(back_source) as source_image:
            selected_image = ImageOps.fit(
                source_image.convert("RGB"),
                (1200, 1200),
                method=Image.Resampling.LANCZOS,
            )
            selected_path = album_dir / "Art" / "Front.jpg"
            selected_path.parent.mkdir(parents=True, exist_ok=True)
            selected_image.save(selected_path, format="JPEG", quality=18)

            larger_image = ImageOps.fit(
                source_image.convert("RGB"),
                (1800, 1800),
                method=Image.Resampling.LANCZOS,
            )
            larger_image.save(
                album_dir / "Art" / "Front-Larger.jpg",
                format="JPEG",
                quality=95,
            )
    except OSError:
        _materialize_independent_album_image(
            back_source,
            album_dir / "Art" / "Front.jpg",
        )
        _materialize_independent_album_image(
            back_source,
            album_dir / "Art" / "Front-Larger.jpg",
        )
    _materialize_independent_album_image(
        front_source,
        album_dir / "Art" / "CD.JPG",
    )
    return active_cover


def materialize_user_owned_cover(album_dir: Path, source_path: Path) -> Path:
    from PIL import Image, ImageOps

    destination_path = album_dir / "cover.jpg"
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with Image.open(source_path) as source_image:
            resized_image = ImageOps.fit(
                source_image.convert("RGB"),
                (640, 640),
                method=Image.Resampling.LANCZOS,
            )
            try:
                resized_image.save(destination_path, format="JPEG", quality=88)
            finally:
                resized_image.close()
    except OSError:
        _materialize_independent_album_image(source_path, destination_path)
    return destination_path.resolve(strict=False)


def restore_reused_fixture09_user_owned_cover(
    library_root: Path,
    cover_specs: list[dict[str, Any]],
) -> Path:
    if len(cover_specs) < 2:
        raise RuntimeError(
            "Restart reuse requires a second staged cover spec for Fixture 09."
        )
    persisted_cover_path = (
        library_root
        / REUSED_FIXTURE09_ARTIST
        / f"{REUSED_FIXTURE09_ALBUM} Fixture 09"
        / "cover.jpg"
    )
    if not persisted_cover_path.is_file():
        raise RuntimeError(
            "Restart reuse requires the persisted Fixture 09 active cover: "
            f"{persisted_cover_path}"
        )
    resolved_cover_path = persisted_cover_path.resolve(strict=True)
    cover_specs[1]["user_owned_cover_path"] = str(resolved_cover_path)
    return resolved_cover_path


def stage_joseph_cover(library_root: Path) -> dict[str, Any]:
    """Stage pinned test-owned art whose bytes identify the Joseph fixture."""
    source_path = resolve_approved_cover_by_sha256(JOSEPH_COVER_SHA256)
    source_bytes = source_path.read_bytes()
    source_hash = hashlib.sha256(source_bytes).hexdigest()
    if source_hash != JOSEPH_COVER_SHA256:
        raise RuntimeError(
            "The configured private player-artwork fixture does not match its pinned SHA-256."
        )
    destination = library_root / "_e2e_cover_pool" / JOSEPH_COVER_FILENAME
    _materialize_album_image(source_path, destination)
    return {
        "cover_id": "synthetic-player-artwork",
        "artist": JOSEPH_ARTIST,
        "album": JOSEPH_ALBUM,
        "year": JOSEPH_YEAR,
        "width": 1200,
        "height": 1200,
        "staged_path": str(destination.resolve(strict=False)),
    }


def _absolute_fixture_path(path: Path) -> Path:
    return path if path.is_absolute() else path.resolve(strict=False)


def _cached_cover_revision(
    source_path: Path,
    revisions_by_source: dict[Path, str],
) -> str:
    source = _absolute_fixture_path(source_path)
    revision = revisions_by_source.get(source)
    if revision is None:
        revision = hashlib.sha256(source.read_bytes()).hexdigest()
        revisions_by_source[source] = revision
    return revision


def build_file_cache(
    config: dict[str, int],
    library_root: Path,
    cover_specs: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, object]], Path, int, int]:
    if not cover_specs:
        raise RuntimeError("The isolated E2E inventory requires at least one staged cover.")
    cover_specs = [dict(spec) for spec in cover_specs]
    # Functional fixture identities must not inherit sanitized asset-catalog labels.
    cover_specs[0].update({
        "artist": REUSED_FIXTURE09_ARTIST,
        "album": REUSED_FIXTURE09_ALBUM,
        "year": REUSED_FIXTURE09_YEAR,
    })
    file_cache: dict[str, dict[str, object]] = {}
    cover_revisions_by_source: dict[Path, str] = {}
    album_count = 0
    artist_count = int(config["artistCount"])
    albums_per_artist = int(config["albumsPerArtist"])
    tracks_per_album = int(config["tracksPerAlbum"])
    playback_track_count = len(PLAYBACK_START_TRACK_FIXTURES)
    if tracks_per_album != playback_track_count:
        raise RuntimeError(
            "The playback-start fixture requires tracksPerAlbum="
            f"{playback_track_count}, received {tracks_per_album}."
        )
    if tracks_per_album != len(TAG_RENAME_FIXTURE_TRACKS):
        raise RuntimeError(
            "The album-rename fixture requires tracksPerAlbum="
            f"{len(TAG_RENAME_FIXTURE_TRACKS)}, received {tracks_per_album}."
        )
    if tracks_per_album != len(TAG_SPLIT_FIXTURE_TRACKS):
        raise RuntimeError(
            "The selected-track split fixture requires tracksPerAlbum="
            f"{len(TAG_SPLIT_FIXTURE_TRACKS)}, received {tracks_per_album}."
        )
    if tracks_per_album != len(TAG_AUTO_NUMBER_FIXTURE_TRACKS):
        raise RuntimeError(
            "The auto-number fixture requires tracksPerAlbum="
            f"{len(TAG_AUTO_NUMBER_FIXTURE_TRACKS)}, received {tracks_per_album}."
        )
    if tracks_per_album < len(DDT_STUDIO_RECORDS_FIXTURE_TRACKS):
        raise RuntimeError(
            "The DDT Studio Records fixture requires at least "
            f"{len(DDT_STUDIO_RECORDS_FIXTURE_TRACKS)} tracks per album, received "
            f"{tracks_per_album}."
        )
    if tracks_per_album < len(DDT_REMIXES_FIXTURE_TRACKS):
        raise RuntimeError(
            "The DDT Remixes fixture requires at least "
            f"{len(DDT_REMIXES_FIXTURE_TRACKS)} tracks per album, received "
            f"{tracks_per_album}."
        )
    for fixture_album, fixture_tracks, _fixture_year in TAG_SPARSE_FIXTURES:
        if tracks_per_album != len(fixture_tracks):
            raise RuntimeError(
                f"The {fixture_album} fixture requires tracksPerAlbum="
                f"{len(fixture_tracks)}, received {tracks_per_album}."
            )
    track_order_fixture_deficit = tracks_per_album - TRACK_ORDER_FIXTURE_TRACK_COUNT
    ddt_renderer_fixture_deficit = (
        tracks_per_album
        - len(DDT_STUDIO_RECORDS_FIXTURE_TRACKS)
        + tracks_per_album
        - len(DDT_REMIXES_FIXTURE_TRACKS)
    )
    joseph_cover = stage_joseph_cover(library_root)
    loop_source = library_root / "loop-source-not-created.mp3"
    first_display_artist_index = min(
        range(artist_count),
        key=lambda index: (
            str(cover_specs[index % len(cover_specs)].get("artist") or "").casefold(),
            index,
        ),
    )
    search_family_slot_count = max(
        len(cover_specs),
        len(SEARCH_FAMILY_ARTISTS),
    )
    if artist_count < search_family_slot_count:
        raise RuntimeError(
            "The isolated E2E inventory needs one artist slot for every search-family fixture."
        )
    family_start_index = artist_count - search_family_slot_count
    search_family_artist_by_index = {
        family_start_index + offset: artist
        for offset, artist in enumerate(SEARCH_FAMILY_ARTISTS)
    }
    alias_fixture_start_index = max(0, family_start_index - len(ALIAS_PARITY_ARTIST_FIXTURES) - 1)
    alias_artist_by_index = {
        alias_fixture_start_index + offset: artist
        for offset, artist in enumerate(ALIAS_PARITY_ARTIST_FIXTURES)
    }
    alias_fixture_indices = set(alias_artist_by_index)
    problematic_artist_index = max(0, family_start_index - 1)
    if problematic_artist_index == first_display_artist_index:
        problematic_artist_index = max(0, problematic_artist_index - 1)
    reserved_indices = {
        first_display_artist_index,
        problematic_artist_index,
        *alias_artist_by_index,
        *search_family_artist_by_index,
    }
    primary_manifest_cover = cover_specs[0]
    primary_manifest_cover_identity = (
        str(primary_manifest_cover.get("artist") or "").strip(),
        str(primary_manifest_cover.get("album") or "").strip(),
        int(primary_manifest_cover.get("year") or 0),
    )
    primary_manifest_cover_lookup_artist_index = next(
        (
            index
            for index in range(artist_count)
            if index not in reserved_indices
            and (
                str(cover_specs[index % len(cover_specs)].get("artist") or "").strip(),
                str(cover_specs[index % len(cover_specs)].get("album") or "").strip(),
                int(cover_specs[index % len(cover_specs)].get("year") or 0),
            )
            == primary_manifest_cover_identity
        ),
        None,
    )
    if primary_manifest_cover_lookup_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for manifest cover lookup.")
    reserved_indices.add(primary_manifest_cover_lookup_artist_index)
    track_credit_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if track_credit_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for track-credit coverage.")
    reserved_indices.add(track_credit_artist_index)
    ordinary_track_credit_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if ordinary_track_credit_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one ordinary artist for track-credit coverage.")
    reserved_indices.add(ordinary_track_credit_artist_index)
    rating_fixture_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if rating_fixture_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for album-rating coverage.")
    reserved_indices.add(rating_fixture_artist_index)
    rarity_fixture_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if rarity_fixture_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for rarity-edit coverage.")
    reserved_indices.add(rarity_fixture_artist_index)
    ddt_studio_records_fixture_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if ddt_studio_records_fixture_artist_index is None:
        raise RuntimeError(
            "The isolated E2E inventory needs one artist for DDT Studio Records coverage."
        )
    reserved_indices.add(ddt_studio_records_fixture_artist_index)
    playback_start_fixture_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if playback_start_fixture_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for playback-start coverage.")
    reserved_indices.add(playback_start_fixture_artist_index)
    cover_matching_fixture_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if cover_matching_fixture_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one artist for cover-matching coverage.")
    reserved_indices.add(cover_matching_fixture_artist_index)
    artist_family_fixture_indices: dict[int, tuple[str, str]] = {}
    for fixture_role, member_artists in (
        ("compilation", COMPILATION_FAMILY_MEMBERS),
        ("control", CONTROL_FAMILY_MEMBERS),
        ("soundtrack", SOUNDTRACK_FAMILY_MEMBERS),
    ):
        for member_artist in member_artists:
            fixture_artist_index = next(
                (index for index in range(artist_count) if index not in reserved_indices),
                None,
            )
            if fixture_artist_index is None:
                raise RuntimeError(
                    "The isolated E2E inventory needs four artists for compilation-family coverage."
                )
            reserved_indices.add(fixture_artist_index)
            artist_family_fixture_indices[fixture_artist_index] = (
                fixture_role,
                member_artist,
            )
    alias_overflow_artist_index = next(
        (index for index in range(artist_count) if index not in reserved_indices),
        None,
    )
    if alias_overflow_artist_index is None:
        raise RuntimeError("The isolated E2E inventory needs one generic artist for fixture balancing.")
    reserved_indices.add(alias_overflow_artist_index)
    generic_artist_indices = [
        index
        for index in range(artist_count)
        if index not in reserved_indices
    ]
    # Each sidebar fixture is one generic artist's album: first every generic artist's
    # first album, then their next albums once the reserved fixtures leave fewer
    # generic artists than sidebar fixtures.
    problematic_sidebar_slots = [
        (artist_index, album_index)
        for album_index in range(albums_per_artist)
        for artist_index in generic_artist_indices
    ][:PROBLEMATIC_TRACK_SIDEBAR_FIXTURE_COUNT]
    if len(problematic_sidebar_slots) != PROBLEMATIC_TRACK_SIDEBAR_FIXTURE_COUNT:
        raise RuntimeError("The isolated E2E inventory needs albums for Problematic Files sidebar scrolling.")
    problematic_sidebar_fixture_number_by_slot = {
        slot: fixture_number
        for fixture_number, slot in enumerate(problematic_sidebar_slots, start=1)
    }
    redistributed_album_count = len(alias_fixture_indices) * max(0, albums_per_artist - 1)
    ddt_gallery_extra_album_count = len(DDT_GALLERY_ALBUMS) - albums_per_artist
    if redistributed_album_count < ddt_gallery_extra_album_count:
        raise RuntimeError(
            "The isolated E2E inventory cannot rebalance enough albums into the "
            "DDT renderer fixture."
        )
    seen_artists: set[str] = set()
    for artist_index in range(artist_count):
        seeded_artist = cover_specs[artist_index % len(cover_specs)]
        base_artist = (
            PROBLEMATIC_METADATA_ARTIST
            if artist_index == problematic_artist_index
            else LASTFM_SCROBBLE_ARTIST
            if artist_index == first_display_artist_index
            else TRACK_CREDIT_ALBUM_ARTIST
            if artist_index == track_credit_artist_index
            else ORDINARY_TRACK_CREDIT_ARTIST
            if artist_index == ordinary_track_credit_artist_index
            else RATING_FIXTURE_ARTIST
            if artist_index == rating_fixture_artist_index
            else RARITY_FIXTURE_ARTIST
            if artist_index == rarity_fixture_artist_index
            else DDT_STUDIO_RECORDS_FIXTURE_ARTIST
            if artist_index == ddt_studio_records_fixture_artist_index
            else PLAYBACK_START_ARTIST
            if artist_index == playback_start_fixture_artist_index
            else COVER_MATCHING_ARTIST
            if artist_index == cover_matching_fixture_artist_index
            else artist_family_fixture_indices[artist_index][1]
            if artist_index in artist_family_fixture_indices
            else TRANSATLANTIC_ARTIST
            if artist_index == alias_overflow_artist_index
            else alias_artist_by_index.get(
                artist_index,
                search_family_artist_by_index.get(
                    artist_index,
                    str(seeded_artist.get("artist") or "").strip() or _artist_name(artist_index),
                ),
            )
        )
        artist = base_artist
        if artist.casefold() in seen_artists:
            artist = f"{base_artist} Fixture {artist_index + 1:03d}"
        seen_artists.add(artist.casefold())
        seen_albums: set[str] = set()
        artist_album_count = (
            1
            if artist_index in alias_fixture_indices
            else len(DDT_GALLERY_ALBUMS)
            if artist_index == ddt_studio_records_fixture_artist_index
            else albums_per_artist + 1
            if artist_index == rarity_fixture_artist_index
            else (
                albums_per_artist
                + redistributed_album_count
                - ddt_gallery_extra_album_count
                - 1
            )
            if artist_index == alias_overflow_artist_index
            else albums_per_artist
        )
        for album_index in range(artist_album_count):
            is_lastfm_scrobble_fixture = (
                artist_index == first_display_artist_index and album_index == 0
            )
            is_joseph_fixture = artist == JOSEPH_ARTIST and album_index == 0
            is_problematic_track_navigation_fixture = (
                artist == PROBLEMATIC_TRACK_ARTIST and album_index == 1
            )
            problematic_sidebar_fixture_number = problematic_sidebar_fixture_number_by_slot.get(
                (artist_index, album_index)
            )
            is_problematic_sidebar_scroll_fixture = problematic_sidebar_fixture_number is not None
            is_track_credit_fixture = (
                artist_index == track_credit_artist_index and album_index == 0
            )
            is_bonus_duration_false_positive_fixture = (
                artist_index == track_credit_artist_index and album_index == 1
            )
            is_bonus_duration_control_fixture = (
                artist_index == track_credit_artist_index and album_index == 2
            )
            is_bonus_duration_numeric_multidisc_fixture = (
                artist_index == track_credit_artist_index and album_index == 3
            )
            is_ordinary_track_credit_fixture = (
                artist_index == ordinary_track_credit_artist_index and album_index == 0
            )
            rating_fixture = (
                RATING_FIXTURES[album_index]
                if artist_index == rating_fixture_artist_index and album_index < len(RATING_FIXTURES)
                else None
            )
            is_rarity_fixture = (
                artist_index == rarity_fixture_artist_index and album_index == 0
            )
            is_tag_backdrop_fixture = (
                artist_index == rarity_fixture_artist_index and album_index == 1
            )
            is_tag_rename_fixture = (
                artist_index == rarity_fixture_artist_index and album_index == 2
            )
            is_tag_split_fixture = (
                artist_index == rarity_fixture_artist_index and album_index == 3
            )
            is_ddt_studio_records_fixture = (
                artist_index == ddt_studio_records_fixture_artist_index
                and album_index == DDT_STUDIO_RECORDS_FIXTURE_ALBUM_INDEX
            )
            is_coverless_ddt_studio_records_fixture = is_ddt_studio_records_fixture
            is_ddt_remixes_fixture = (
                artist_index == ddt_studio_records_fixture_artist_index
                and album_index == DDT_REMIXES_FIXTURE_ALBUM_INDEX
            )
            sparse_tag_fixture = (
                TAG_SPARSE_FIXTURES[album_index - 4]
                if (
                    artist_index == rarity_fixture_artist_index
                    and 4 <= album_index < 4 + len(TAG_SPARSE_FIXTURES)
                )
                else None
            )
            is_track_order_fixture = (
                artist_index == rarity_fixture_artist_index
                and album_index == TRACK_ORDER_FIXTURE_ALBUM_INDEX
            )
            is_track_order_balance_album = (
                artist_index == rarity_fixture_artist_index
                and album_index == TRACK_ORDER_FIXTURE_BALANCE_ALBUM_INDEX
            )
            is_tag_auto_number_fixture = (
                artist_index == rarity_fixture_artist_index
                and album_index == TAG_AUTO_NUMBER_FIXTURE_ALBUM_INDEX
            )
            is_playback_start_fixture = (
                artist_index == playback_start_fixture_artist_index and album_index == 0
            )
            is_cover_matching_fixture = (
                artist_index == cover_matching_fixture_artist_index and album_index == 0
            )
            artist_family_fixture = artist_family_fixture_indices.get(artist_index)
            is_compilation_family_fixture = (
                artist_family_fixture == ("compilation", COMPILATION_FAMILY_MEMBERS[0])
                and album_index == 0
            )
            is_control_family_fixture = (
                artist_family_fixture == ("control", CONTROL_FAMILY_MEMBERS[0])
                and album_index == 0
            )
            is_soundtrack_family_fixture = (
                artist_family_fixture == ("soundtrack", SOUNDTRACK_FAMILY_MEMBERS[0])
                and album_index == 0
            )
            is_artist_family_solo_fixture = bool(
                artist_family_fixture
                and album_index
                == (
                    1
                    if artist_family_fixture[1]
                    in {
                        COMPILATION_FAMILY_MEMBERS[0],
                        CONTROL_FAMILY_MEMBERS[0],
                        SOUNDTRACK_FAMILY_MEMBERS[0],
                    }
                    else 0
                )
            )
            is_progressive_candidate_fixture = (
                artist_index == primary_manifest_cover_lookup_artist_index
                and album_index == 6
            )
            is_automatic_candidate_fixture = (
                artist_index == primary_manifest_cover_lookup_artist_index
                and album_index == 7
            )
            is_user_owned_improvement_fixture = (
                artist_index == primary_manifest_cover_lookup_artist_index
                and album_index == 8
            )
            cover = joseph_cover if is_joseph_fixture else seeded_artist
            user_owned_cover_source = (
                cover_specs[1] if is_user_owned_improvement_fixture else None
            )
            alias_album = (
                (COVER_LOOKUP_CONJUNCTION_ALBUM, COVER_LOOKUP_CONJUNCTION_YEAR)
                if album_index == 0 and artist == COVER_LOOKUP_CONJUNCTION_ARTIST
                else ALIAS_PARITY_ARTIST_FIXTURES.get(artist)
                if album_index == 0
                else None
            )
            base_album = (
                PROBLEMATIC_ENCODING_ALBUM
                if artist_index == problematic_artist_index and album_index == 0
                else PROBLEMATIC_MISSING_METADATA_ALBUM
                if artist_index == problematic_artist_index and album_index == 1
                else PROBLEMATIC_LEGACY_IGNORED_ALBUM
                if artist_index == problematic_artist_index and album_index == 2
                else LASTFM_SCROBBLE_ALBUM
                if is_lastfm_scrobble_fixture
                else JOSEPH_ALBUM
                if is_joseph_fixture
                else TRANSATLANTIC_NEAL_ALBUM
                if artist == JOSEPH_ARTIST and album_index == 2
                else PROBLEMATIC_TRACK_ALBUM
                if is_problematic_track_navigation_fixture
                else f"Comfortably Numb Sidebar Fixture {problematic_sidebar_fixture_number:02d}"
                if is_problematic_sidebar_scroll_fixture
                else TRACK_CREDIT_ALBUM
                if is_track_credit_fixture
                else BONUS_DURATION_FALSE_POSITIVE_ALBUM
                if is_bonus_duration_false_positive_fixture
                else BONUS_DURATION_CONTROL_ALBUM
                if is_bonus_duration_control_fixture
                else BONUS_DURATION_NUMERIC_MULTIDISC_ALBUM
                if is_bonus_duration_numeric_multidisc_fixture
                else ORDINARY_TRACK_CREDIT_ALBUM
                if is_ordinary_track_credit_fixture
                else rating_fixture[1]
                if rating_fixture
                else RARITY_FIXTURE_ALBUM
                if is_rarity_fixture
                else TAG_BACKDROP_FIXTURE_ALBUM
                if is_tag_backdrop_fixture
                else TAG_RENAME_FIXTURE_ALBUM
                if is_tag_rename_fixture
                else TAG_SPLIT_FIXTURE_ALBUM
                if is_tag_split_fixture
                else DDT_GALLERY_ALBUMS[album_index][1]
                if (
                    artist_index == ddt_studio_records_fixture_artist_index
                    and album_index < len(DDT_GALLERY_ALBUMS)
                )
                else sparse_tag_fixture[0]
                if sparse_tag_fixture
                else TRACK_ORDER_FIXTURE_ALBUM
                if is_track_order_fixture
                else TAG_AUTO_NUMBER_FIXTURE_ALBUM
                if is_tag_auto_number_fixture
                else PLAYBACK_START_ALBUM
                if is_playback_start_fixture
                else COVER_MATCHING_ALBUM
                if is_cover_matching_fixture
                else COMPILATION_FAMILY_ALBUM
                if is_compilation_family_fixture
                else CONTROL_FAMILY_ALBUM
                if is_control_family_fixture
                else SOUNDTRACK_FAMILY_ALBUM
                if is_soundtrack_family_fixture
                else ARTIST_FAMILY_SOLO_ALBUMS[artist]
                if is_artist_family_solo_fixture
                else alias_album[0]
                if alias_album
                else str(cover.get("album") or "").strip() or _album_name(album_index)
            )
            album = base_album
            if album.casefold() in seen_albums:
                album = f"{base_album} Fixture {album_index + 1:02d}"
            seen_albums.add(album.casefold())
            year = (
                LASTFM_SCROBBLE_YEAR
                if is_lastfm_scrobble_fixture
                else JOSEPH_YEAR
                if is_joseph_fixture
                else 2023
                if is_problematic_track_navigation_fixture
                else PROBLEMATIC_LEGACY_IGNORED_YEAR
                if (
                    artist_index == problematic_artist_index
                    and album_index == 2
                )
                else RATING_FIXTURE_YEAR
                if rating_fixture
                else RARITY_FIXTURE_YEAR
                if is_rarity_fixture
                else TAG_BACKDROP_FIXTURE_YEAR
                if is_tag_backdrop_fixture
                else TAG_RENAME_FIXTURE_YEAR
                if is_tag_rename_fixture or is_tag_split_fixture
                else DDT_GALLERY_ALBUMS[album_index][0]
                if (
                    artist_index == ddt_studio_records_fixture_artist_index
                    and album_index < len(DDT_GALLERY_ALBUMS)
                )
                else sparse_tag_fixture[2]
                if sparse_tag_fixture
                else TRACK_ORDER_FIXTURE_YEAR
                if is_track_order_fixture
                else TAG_AUTO_NUMBER_FIXTURE_YEAR
                if is_tag_auto_number_fixture
                else PLAYBACK_START_YEAR
                if is_playback_start_fixture
                else COVER_MATCHING_YEAR
                if is_cover_matching_fixture
                else ARTIST_FAMILY_FIXTURE_YEAR
                if (
                    is_compilation_family_fixture
                    or is_control_family_fixture
                    or is_soundtrack_family_fixture
                    or is_artist_family_solo_fixture
                )
                else alias_album[1]
                if alias_album
                else int(cover.get("year") or 0) or (1995 + (album_index % 25))
            )
            is_problematic_fixture_album = (
                artist_index == problematic_artist_index and album_index in {0, 1}
            )
            album_directory_name = (
                "Questions"
                if (
                    artist_index == problematic_artist_index
                    and album_index == 2
                )
                else album.replace(":", " -")
            )
            artist_directory_name = (
                "Three Stars Artist"
                if artist == "***"
                else "Snow White Composite Credit"
                if artist == SNOW_WHITE_RAW_ARTIST
                else artist
            )
            if (
                artist in MORSE_ALIAS_FIXTURES
                or artist in NEAL_MORSE_FAMILY_ARTISTS
                or artist == TRANSATLANTIC_ARTIST
            ):
                album_dir = (
                    library_root
                    / "Progressive Projects"
                    / "Morse Family"
                    / artist_directory_name
                    / album_directory_name
                )
            elif artist in FLOWER_KINGS_FAMILY_ARTISTS:
                album_dir = (
                    library_root
                    / "Progressive Projects"
                    / "Flower Kings Family"
                    / artist_directory_name
                    / album_directory_name
                )
            elif artist in WHITESPACE_FAMILY_FIXTURES:
                album_dir = (
                    library_root
                    / "Progressive Projects"
                    / "Whitespace Family"
                    / artist_directory_name
                    / album_directory_name
                )
            elif (
                is_artist_family_solo_fixture
                and artist_family_fixture
                and artist_family_fixture[0] == "soundtrack"
            ):
                album_dir = (
                    library_root
                    / "OST"
                    / "!!Movies"
                    / artist_directory_name
                    / album_directory_name
                )
            elif is_soundtrack_family_fixture:
                album_dir = (
                    library_root
                    / "Soundtracks"
                    / "Shared Film"
                    / artist_directory_name
                    / album_directory_name
                )
            else:
                album_dir = library_root / artist_directory_name / album_directory_name
            is_first_display_album = (
                artist_index == first_display_artist_index and album_index == 0
            )
            is_primary_manifest_cover_lookup_album = (
                album_index == 0
                and artist == str(cover_specs[0].get("artist") or "").strip()
                and album == str(cover_specs[0].get("album") or "").strip()
                and year == int(cover_specs[0].get("year") or 0)
            )
            is_partial_cover_lookup_mutation_fixture = (
                artist_index == primary_manifest_cover_lookup_artist_index
                and album_index == 1
            )
            if is_joseph_fixture:
                active_cover_path = _materialize_album_image(
                    Path(str(cover["staged_path"])),
                    album_dir / JOSEPH_COVER_FILENAME,
                )
            elif (
                is_coverless_ddt_studio_records_fixture
                or is_problematic_track_navigation_fixture
                or is_progressive_candidate_fixture
                or is_automatic_candidate_fixture
            ):
                active_cover_path = None
            elif is_primary_manifest_cover_lookup_album:
                active_cover_path = materialize_cover_lookup_album_art(
                    album_dir,
                    cover_specs,
                )
            elif is_first_display_album:
                active_cover_path, _other_art_path = materialize_album_art(album_dir, cover)
            elif is_partial_cover_lookup_mutation_fixture:
                active_cover_path = _materialize_independent_album_image(
                    Path(str(cover["staged_path"])),
                    album_dir / "cover.jpg",
                )
            elif is_user_owned_improvement_fixture:
                active_cover_path = materialize_user_owned_cover(
                    album_dir,
                    Path(str(user_owned_cover_source["staged_path"])),
                )
                user_owned_cover_source["user_owned_cover_path"] = str(
                    active_cover_path.resolve()
                )
            else:
                active_cover_path = _materialize_album_image(
                    Path(str(cover["staged_path"])),
                    album_dir / "cover.jpg",
                )
            active_cover_revision = (
                None
                if (
                    is_coverless_ddt_studio_records_fixture
                    or is_problematic_track_navigation_fixture
                    or is_progressive_candidate_fixture
                    or is_automatic_candidate_fixture
                )
                else _cached_cover_revision(
                    active_cover_path
                    if is_user_owned_improvement_fixture
                    else
                    Path(str(cover["staged_path"])),
                    cover_revisions_by_source,
                )
            )
            album_count += 1
            album_track_count = (
                TRACK_ORDER_FIXTURE_TRACK_COUNT
                if is_track_order_fixture
                else tracks_per_album + track_order_fixture_deficit + ddt_renderer_fixture_deficit
                if is_track_order_balance_album
                else len(DDT_STUDIO_RECORDS_FIXTURE_TRACKS)
                if is_ddt_studio_records_fixture
                else len(DDT_REMIXES_FIXTURE_TRACKS)
                if is_ddt_remixes_fixture
                else len(RARITY_FIXTURE_TRACKS)
                if is_rarity_fixture
                else len(TAG_BACKDROP_FIXTURE_TRACKS)
                if is_tag_backdrop_fixture
                else tracks_per_album
            )
            for track_index in range(album_track_count):
                track_number = track_index + 1
                stored_track_number = (
                    track_index - 2
                    if is_bonus_duration_numeric_multidisc_fixture and track_index >= 3
                    else track_number
                )
                title = f"{album} Track {track_number}"
                track_artist = artist
                track_path = album_dir / f"{track_number:02d} - Track {track_number}.mp3"
                if (
                    artist == JOSEPH_ARTIST
                    and album == TRANSATLANTIC_NEAL_ALBUM
                    and track_index == 0
                ):
                    title = NEAL_SCOPE_TRACK_TITLE
                if is_rarity_fixture:
                    rarity_track = RARITY_FIXTURE_TRACKS[track_index]
                    title = str(rarity_track["title"])
                    track_path = album_dir / str(rarity_track["filename"])
                    stored_track_number = int(rarity_track.get("track_number") or track_number)
                if is_tag_backdrop_fixture:
                    backdrop_track = TAG_BACKDROP_FIXTURE_TRACKS[track_index]
                    title = str(backdrop_track["title"])
                    track_path = album_dir / str(backdrop_track["filename"])
                if is_tag_rename_fixture:
                    rename_track = TAG_RENAME_FIXTURE_TRACKS[track_index]
                    title = str(rename_track["title"])
                    track_path = album_dir / str(rename_track["filename"])
                if is_tag_split_fixture:
                    split_track = TAG_SPLIT_FIXTURE_TRACKS[track_index]
                    title = str(split_track["title"])
                    track_path = album_dir / str(split_track["filename"])
                if is_tag_auto_number_fixture:
                    auto_number_track = TAG_AUTO_NUMBER_FIXTURE_TRACKS[track_index]
                    title = str(auto_number_track["title"])
                    track_path = album_dir / str(auto_number_track["filename"])
                if is_ddt_studio_records_fixture:
                    ddt_track = DDT_STUDIO_RECORDS_FIXTURE_TRACKS[track_index]
                    title = str(ddt_track["title"])
                    track_path = album_dir / str(ddt_track["filename"])
                if is_ddt_remixes_fixture:
                    ddt_track = DDT_REMIXES_FIXTURE_TRACKS[track_index]
                    title = str(ddt_track["title"])
                    track_path = album_dir / str(ddt_track["filename"])
                if sparse_tag_fixture:
                    sparse_track = sparse_tag_fixture[1][track_index]
                    title = str(sparse_track["title"])
                    track_path = album_dir / str(sparse_track["filename"])
                if is_track_order_fixture:
                    track_order_track = TRACK_ORDER_FIXTURE_TRACKS[track_index]
                    title = str(track_order_track["title"])
                    track_path = album_dir / str(track_order_track["filename"])
                if is_playback_start_fixture:
                    playback_track = PLAYBACK_START_TRACK_FIXTURES[track_index]
                    title = str(playback_track["title"])
                    track_path = album_dir / str(playback_track["filename"])
                if is_lastfm_scrobble_fixture and track_index == 0:
                    title = LASTFM_SCROBBLE_TRACK
                    track_path = album_dir / f"01 - {LASTFM_SCROBBLE_TRACK}.mp3"
                    loop_source = track_path
                if is_track_credit_fixture:
                    fixture_title, fixture_artist = TRACK_CREDIT_TRACK_FIXTURES[
                        track_index % len(TRACK_CREDIT_TRACK_FIXTURES)
                    ]
                    track_artist = fixture_artist
                    if track_index < len(TRACK_CREDIT_TRACK_FIXTURES):
                        title = fixture_title
                        track_path = album_dir / f"{track_number:02d} - Credit Signal {track_number}.mp3"
                if is_compilation_family_fixture:
                    track_artist = COMPILATION_FAMILY_MEMBERS[
                        track_index % len(COMPILATION_FAMILY_MEMBERS)
                    ]
                    title = f"Compilation Signal {track_number:02d}"
                if is_control_family_fixture:
                    track_artist = CONTROL_FAMILY_MEMBERS[
                        track_index % len(CONTROL_FAMILY_MEMBERS)
                    ]
                    title = f"Control Signal {track_number:02d}"
                    track_path = (
                        album_dir
                        / f"Disc {(track_index % len(CONTROL_FAMILY_MEMBERS)) + 1}"
                        / f"{track_number:02d} - Track {track_number}.mp3"
                    )
                if is_soundtrack_family_fixture:
                    track_artist = SOUNDTRACK_FAMILY_MEMBERS[
                        track_index % len(SOUNDTRACK_FAMILY_MEMBERS)
                    ]
                    title = f"Soundtrack Signal {track_number:02d}"
                if is_ordinary_track_credit_fixture and track_index == 0:
                    title = ORDINARY_TRACK_CREDIT_TITLE
                    track_path = album_dir / "01 - Ordinary Feature Signal.mp3"
                elif is_ordinary_track_credit_fixture and track_index == 1:
                    title = ORDINARY_ARTIST_MARKER_TRACK_TITLE
                    track_artist = ORDINARY_ARTIST_MARKER_TRACK_ARTIST
                    track_path = album_dir / "02 - Artist Marker Signal.mp3"
                elif is_ordinary_track_credit_fixture and track_index == 2:
                    title = ORDINARY_GROUPED_FEATURE_TRACK_TITLE
                    track_artist = ORDINARY_GROUPED_FEATURE_TRACK_ARTIST
                    track_path = album_dir / "03 - Grouped Feature Signal.mp3"
                elif is_ordinary_track_credit_fixture and track_index == 3:
                    title = "Semicolon Feature Signal"
                    track_artist = f"{ORDINARY_TRACK_CREDIT_ARTIST}; Guest One; Guest Two; Guest One"
                    track_path = album_dir / "04 - Semicolon Feature Signal.mp3"
                if artist == SNOW_WHITE_RAW_ARTIST and album == SNOW_WHITE_ALBUM:
                    track_artist = SNOW_WHITE_TRACK_ARTISTS[
                        track_index % len(SNOW_WHITE_TRACK_ARTISTS)
                    ]
                is_problematic_track_navigation_target = (
                    is_problematic_track_navigation_fixture
                    and track_number == PROBLEMATIC_TRACK_NUMBER
                )
                if is_problematic_track_navigation_target:
                    title = PROBLEMATIC_TRACK_TITLE
                    track_path = album_dir / f"{track_number:02d} - {PROBLEMATIC_TRACK_TITLE}.mp3"
                elif is_problematic_track_navigation_fixture and track_number == 1:
                    title = PROBLEMATIC_TRACK_HEALTHY_TITLE
                    track_path = album_dir / f"{track_number:02d} - {PROBLEMATIC_TRACK_HEALTHY_TITLE}.mp3"
                if is_problematic_sidebar_scroll_fixture and track_number == 1:
                    title = PROBLEMATIC_TRACK_TITLE
                    track_path = album_dir / f"{track_number:02d} - {PROBLEMATIC_TRACK_TITLE}.mp3"
                if is_problematic_fixture_album and album_index == 0 and track_number == 1:
                    title = PROBLEMATIC_ENCODING_TRACK_TITLE
                    track_artist = PROBLEMATIC_ENCODING_TRACK_ARTIST
                duration_seconds = (
                    60
                    if is_bonus_duration_false_positive_fixture
                    else 60
                    if is_bonus_duration_control_fixture and track_index < 3
                    else 90
                    if is_bonus_duration_control_fixture
                    else 60
                    if is_bonus_duration_numeric_multidisc_fixture
                    else 4
                    if (
                        is_rarity_fixture
                        or is_tag_backdrop_fixture
                        or is_tag_rename_fixture
                        or is_tag_split_fixture
                        or is_tag_auto_number_fixture
                        or is_ddt_studio_records_fixture
                        or is_ddt_remixes_fixture
                        or sparse_tag_fixture
                    )
                    else int(PLAYBACK_START_TRACK_FIXTURES[track_index]["duration_seconds"])
                    if is_playback_start_fixture
                    else 180 + ((artist_index + album_index + track_index) % 90)
                )
                resolved_track_path = _absolute_fixture_path(track_path)
                file_cache[str(resolved_track_path)] = {
                    "path": str(resolved_track_path),
                    "mtime": 0.0,
                    "size": 0,
                    "album": album,
                    "album_artist": (
                        SNOW_WHITE_DISPLAY_ARTIST
                        if artist == SNOW_WHITE_RAW_ARTIST and album == SNOW_WHITE_ALBUM
                        else COMPILATION_FAMILY_SOURCE_ARTIST
                        if is_compilation_family_fixture
                        else CONTROL_FAMILY_SOURCE_ARTIST
                        if is_control_family_fixture
                        else SOUNDTRACK_FAMILY_SOURCE_ARTIST
                        if is_soundtrack_family_fixture
                        else artist
                    ),
                    "title": title,
                    "track_number": (
                        None
                        if (
                            is_problematic_fixture_album
                            or (is_problematic_track_navigation_fixture and track_number >= 2)
                            or (is_problematic_sidebar_scroll_fixture and track_number == 1)
                            or is_track_order_fixture
                        )
                        else stored_track_number
                    ),
                    "disc_number": (
                        None
                        if (
                            is_track_order_fixture
                            or (
                                is_bonus_duration_numeric_multidisc_fixture
                                and track_index < 3
                            )
                        )
                        else 2
                        if (
                            (is_bonus_duration_control_fixture and track_index >= 3)
                            or (
                                is_bonus_duration_numeric_multidisc_fixture
                                and track_index >= 3
                            )
                        )
                        else 1
                    ),
                    "disc_number_raw": (
                        None
                        if (
                            is_track_order_fixture
                            or (
                                is_bonus_duration_numeric_multidisc_fixture
                                and track_index < 3
                            )
                        )
                        else "Bonus Disc"
                        if (
                            is_bonus_duration_false_positive_fixture
                            or (is_bonus_duration_control_fixture and track_index >= 3)
                        )
                        else "2"
                        if (
                            is_bonus_duration_numeric_multidisc_fixture
                            and track_index >= 3
                        )
                        else "1"
                    ),
                    "artist": track_artist,
                    "duration_seconds": duration_seconds,
                    "duration_display": _format_duration(duration_seconds),
                    "cover_path": (
                        None
                        if (
                            is_problematic_fixture_album
                            or is_problematic_track_navigation_fixture
                            or is_coverless_ddt_studio_records_fixture
                            or is_progressive_candidate_fixture
                            or is_automatic_candidate_fixture
                        )
                        else str(active_cover_path)
                    ),
                    "cover_revision": (
                        None
                        if (
                            is_problematic_fixture_album
                            or is_problematic_track_navigation_fixture
                            or is_coverless_ddt_studio_records_fixture
                            or is_progressive_candidate_fixture
                            or is_automatic_candidate_fixture
                        )
                        else active_cover_revision
                    ),
                    "local_cover_width": (
                        None
                        if (
                            is_coverless_ddt_studio_records_fixture
                            or is_progressive_candidate_fixture
                            or is_automatic_candidate_fixture
                        )
                        else 600
                        if is_primary_manifest_cover_lookup_album
                        else 640
                        if is_user_owned_improvement_fixture
                        else cover.get("width")
                    ),
                    "local_cover_height": (
                        None
                        if (
                            is_coverless_ddt_studio_records_fixture
                            or is_progressive_candidate_fixture
                            or is_automatic_candidate_fixture
                        )
                        else 600
                        if is_primary_manifest_cover_lookup_album
                        else 640
                        if is_user_owned_improvement_fixture
                        else cover.get("height")
                    ),
                    "cover_selection_origin": (
                        "user" if is_user_owned_improvement_fixture else None
                    ),
                    "remote_cover_url": (
                        "https://existing-cover.example/user-owned-cover.jpg"
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "remote_cover_thumbnail_url": (
                        "https://existing-cover.example/user-owned-thumbnail.jpg"
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "remote_cover_source": (
                        "fixture-existing" if is_user_owned_improvement_fixture else None
                    ),
                    "remote_cover_source_label": (
                        "Fixture Existing Cover"
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "remote_cover_album_url": (
                        "https://existing-cover.example/user-owned-album"
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "remote_cover_width": (
                        640
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "remote_cover_height": (
                        640
                        if is_user_owned_improvement_fixture
                        else None
                    ),
                    "year": (
                        DDT_STUDIO_RECORDS_TOUCHED_TRACK_YEAR
                        if (
                            is_ddt_studio_records_fixture
                            and track_number in DDT_STUDIO_RECORDS_TOUCHED_TRACK_NUMBERS
                        )
                        else None
                        if (
                            is_problematic_fixture_album
                            or (
                                is_problematic_track_navigation_fixture
                                and track_number in {5, 7}
                            )
                            or (
                                is_ddt_studio_records_fixture
                                and track_number in DDT_STUDIO_RECORDS_YEARLESS_TRACK_NUMBERS
                            )
                        )
                        else year
                    ),
                    "release_date": (
                        f"{DDT_STUDIO_RECORDS_TOUCHED_TRACK_YEAR}-01-01"
                        if (
                            is_ddt_studio_records_fixture
                            and track_number in DDT_STUDIO_RECORDS_TOUCHED_TRACK_NUMBERS
                        )
                        else None
                        if (
                            is_problematic_fixture_album
                            or (
                                is_ddt_studio_records_fixture
                                and track_number in DDT_STUDIO_RECORDS_YEARLESS_TRACK_NUMBERS
                            )
                        )
                        else f"{year}-01-01"
                    ),
                    "genre": TAG_SPARSE_FIXTURE_GENRE if sparse_tag_fixture else None,
                    "edition": (
                        None
                        if (
                            is_rarity_fixture
                            or (artist == SNOW_WHITE_RAW_ARTIST and album == SNOW_WHITE_ALBUM)
                            or is_cover_matching_fixture
                            or is_ddt_studio_records_fixture
                        )
                        else "Fixture Edition"
                    ),
                    "album_rating": fixture_album_rating(
                        rating_fixture,
                        artist_index,
                        album_index,
                    ),
                    "library_root_id": "isolated-e2e-root",
                    "library_root_category": "main_library",
                    "exception_type": None,
                    # The generated files carry no compilation tag (TCMP), as a fresh read reports.
                    "compilation_tag": None,
                    "metadata_schema_version": FILE_METADATA_SCHEMA_VERSION,
                    "comment": (
                        f"{TRACK_DESCRIPTION} artist={artist_index} album={album_index} "
                        f"track={track_index} checksum={artist_index:03d}-{album_index:03d}-{track_index:03d}"
                    ),
                }
    ensure_playable_loop_source(loop_source)
    loop_stat = loop_source.stat()
    resolved_loop_source = _absolute_fixture_path(loop_source)
    file_cache[str(resolved_loop_source)]["mtime"] = loop_stat.st_mtime
    file_cache[str(resolved_loop_source)]["size"] = loop_stat.st_size
    return file_cache, loop_source, artist_count, album_count


def materialize_fixture_track_files(
    file_cache: dict[str, dict[str, object]],
    playable_loop_source: Path,
) -> None:
    from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1, TPE2, TPOS, TRCK, TXXX

    loop_path = _absolute_fixture_path(playable_loop_source)
    playback_album_dir = loop_path.parent
    scrobble_journey_source: Path | None = None
    prepared_parent_dirs: set[Path] = set()
    for cache_path, metadata in file_cache.items():
        track_path = _absolute_fixture_path(
            Path(str(metadata.get("path") or cache_path))
        )
        if track_path != loop_path:
            track_parent = track_path.parent
            if track_parent not in prepared_parent_dirs:
                track_parent.mkdir(parents=True, exist_ok=True)
                prepared_parent_dirs.add(track_parent)
            is_player_artwork_fixture_album = (
                str(metadata.get("album_artist") or "").strip() == JOSEPH_ARTIST
                and str(metadata.get("album") or "").strip() == JOSEPH_ALBUM
            )
            is_track_credit_player_fixture_album = (
                str(metadata.get("album_artist") or "").strip()
                == TRACK_CREDIT_ALBUM_ARTIST
                and str(metadata.get("album") or "").strip() == TRACK_CREDIT_ALBUM
            )
            is_cover_persistence_fixture_track = (
                str(metadata.get("album_artist") or "").strip()
                == COVER_PERSISTENCE_ARTIST
                and str(metadata.get("album") or "").strip()
                == COVER_PERSISTENCE_ALBUM
            )
            is_cover_candidate_scan_fixture_track = (
                str(metadata.get("album_artist") or "").strip() == "Mastodon"
                and str(metadata.get("album") or "").strip()
                in {
                    "Crack The Skye",
                    "Crack The Skye Fixture 08",
                    "Crack The Skye Fixture 09",
                }
            )
            is_problematic_encoding_fixture_track = (
                str(metadata.get("album_artist") or "").strip()
                == PROBLEMATIC_METADATA_ARTIST
                and str(metadata.get("album") or "").strip()
                == PROBLEMATIC_ENCODING_ALBUM
            )
            in_playback_album = track_path.parent == playback_album_dir
            copy_playable_source = (
                in_playback_album
                or is_player_artwork_fixture_album
                or is_track_credit_player_fixture_album
                or is_cover_persistence_fixture_track
                or is_cover_candidate_scan_fixture_track
                or is_problematic_encoding_fixture_track
            )
            created_track = False
            try:
                if in_playback_album and scrobble_journey_source is None:
                    # The album's first later track is generated in place; the rest copy it.
                    ensure_playable_loop_source(
                        track_path, duration_seconds=LASTFM_SCROBBLE_JOURNEY_TRACK_SECONDS,
                    )
                    scrobble_journey_source = track_path
                elif copy_playable_source:
                    source_path = scrobble_journey_source if in_playback_album else loop_path
                    with source_path.open("rb") as source, track_path.open("xb") as target:
                        shutil.copyfileobj(source, target)
                else:
                    track_path.touch(exist_ok=False)
                created_track = True
            except FileExistsError:
                if not track_path.is_file():
                    raise
            if created_track and is_problematic_encoding_fixture_track:
                try:
                    tags = ID3(track_path)
                except ID3NoHeaderError:
                    tags = ID3()
                for frame_id in ("TALB", "TDRC", "TIT2", "TPE1", "TPE2", "TRCK"):
                    tags.delall(frame_id)
                album_artist = str(metadata.get("album_artist") or "").strip()
                track_artist = str(metadata.get("artist") or album_artist).strip()
                tags.add(TPE1(encoding=3, text=[track_artist]))
                tags.add(TPE2(encoding=3, text=[album_artist]))
                tags.add(TALB(encoding=3, text=[str(metadata.get("album") or "").strip()]))
                tags.add(TIT2(encoding=3, text=[str(metadata.get("title") or track_path.stem).strip()]))
                track_number = metadata.get("track_number")
                if track_number is not None:
                    tags.add(TRCK(encoding=3, text=[str(int(track_number))]))
                release_date = str(
                    metadata.get("release_date") or metadata.get("year") or ""
                ).strip()
                if release_date:
                    tags.add(TDRC(encoding=3, text=[release_date]))
                tags.save(track_path)
            if created_track and (
                is_cover_persistence_fixture_track
                or is_cover_candidate_scan_fixture_track
            ):
                try:
                    tags = ID3(track_path)
                except ID3NoHeaderError:
                    tags = ID3()
                for frame_id in (
                    "TALB",
                    "TDRC",
                    "TIT2",
                    "TPE1",
                    "TPE2",
                    "TPOS",
                    "TRCK",
                    "TXXX:Album Edition",
                ):
                    tags.delall(frame_id)
                album_artist = str(metadata.get("album_artist") or "").strip()
                track_artist = str(metadata.get("artist") or album_artist).strip()
                release_date = str(
                    metadata.get("release_date") or metadata.get("year") or ""
                ).strip()
                tags.add(TPE1(encoding=3, text=[track_artist]))
                tags.add(TPE2(encoding=3, text=[album_artist]))
                tags.add(TALB(encoding=3, text=[str(metadata.get("album") or "").strip()]))
                tags.add(TIT2(encoding=3, text=[str(metadata.get("title") or track_path.stem).strip()]))
                tags.add(TRCK(encoding=3, text=[str(int(metadata.get("track_number") or 0))]))
                tags.add(TPOS(encoding=3, text=[str(int(metadata.get("disc_number") or 0))]))
                tags.add(TDRC(encoding=3, text=[release_date]))
                edition = str(metadata.get("edition") or "").strip()
                if edition:
                    tags.add(TXXX(encoding=3, desc="Album Edition", text=[edition]))
                tags.save(track_path)
        track_stat = track_path.stat()
        metadata["mtime"] = track_stat.st_mtime
        metadata["size"] = track_stat.st_size


def configure_isolated_environment(
    temp_root: Path,
    runtime_database_url: str,
    provider_port: int,
    *,
    use_seeded_cover_misses: bool = False,
) -> Path:
    app_data_dir = temp_root / "app-data"
    library_root = temp_root / "media"
    session_dir = temp_root / "session"
    temp_dir = temp_root / "tmp"
    settings_browse_base = temp_root / "settings-root-picker-fixture"
    for name in ("Main additional", "Hoard additional", "Incoming additional"):
        (settings_browse_base / name).mkdir(parents=True, exist_ok=True)
    for path in (app_data_dir, library_root, session_dir, temp_dir):
        path.mkdir(parents=True, exist_ok=True)
    environment = {
        "MUSIC_DIR": str(library_root),
        "MUSIC_APP_DATA_DIR": str(app_data_dir),
        "MUSIC_BULK_COVER_NEGATIVE_CACHE_TTL_SECONDS": (
            "43200" if use_seeded_cover_misses else "0"
        ),
        "MUSIC_BULK_COVER_JOB_WORKERS": "4",
        "ALBUM_HAVEN_APP_DATABASE_URL": runtime_database_url,
        "ALBUM_HAVEN_LIBRARY_BROWSE_BASES": json.dumps([str(settings_browse_base)]),
        "ALBUM_HAVEN_PERSISTENCE_DEFAULT": "postgres",
        "ALBUM_HAVEN_COVER_PROVIDER_GROUPS": "music_services,manual_urls,discogs,cover_art_archive",
        "ALBUM_HAVEN_ENABLED_MUSIC_SERVICES": "apple",
        "COVER_LOOKUP_PROVIDER_DEADLINE_SECONDS": "24",
        "APPLE_API_BASE_URL": f"http://127.0.0.1:{provider_port}/itunes",
        "DUCKDUCKGO_SEARCH_BASE_URL": (
            f"http://127.0.0.1:{provider_port}/duckduckgo-search"
        ),
        "BING_SEARCH_BASE_URL": f"http://127.0.0.1:{provider_port}/bing-search",
        "MUSICBRAINZ_BASE_URL": f"http://127.0.0.1:{provider_port}/musicbrainz",
        "COVER_ART_ARCHIVE_BASE_URL": f"http://127.0.0.1:{provider_port}/coverartarchive",
        "DISCOGS_API_BASE_URL": f"http://127.0.0.1:{provider_port}/discogs",
        "MUSIC_CACHE_MAX_AGE_SECONDS": "0",
        "MUSICBRAINZ_ENABLED": "1",
        "DISCOGS_CONSUMER_KEY": "",
        "DISCOGS_CONSUMER_SECRET": "",
        "ACOUSTID_APP_KEY": "",
        "ACOUSTID_USER_KEY": "",
        "SPOTIFY_CLIENT_ID": "",
        "SPOTIFY_CLIENT_SECRET": "",
        "LASTFM_API_KEY": LASTFM_FAKE_API_KEY,
        "LASTFM_API_SECRET": LASTFM_FAKE_API_SECRET,
        "LASTFM_API_ROOT": f"http://127.0.0.1:{provider_port}/lastfm",
        "LASTFM_SESSION": "",
        "LASTFM_SESSION_KEY": "",
        "LASTFM_USERNAME": "",
        # Password screening reads the fixture's range, never the public Pwned Passwords service.
        "ALBUM_HAVEN_HIBP_RANGE_URL_TEMPLATE": f"http://127.0.0.1:{provider_port}/range/{{}}",
        # Provider payloads use a public-looking hostname so production candidate
        # sanitization is exercised. The fixture-owned proxy keeps those external
        # HTTP reads on loopback without adding an application test branch.
        "HTTP_PROXY": f"http://127.0.0.1:{provider_port}",
        "http_proxy": f"http://127.0.0.1:{provider_port}",
        "ALBUM_HAVEN_OUTBOUND_PRIVATE_HOSTS": f"127.0.0.1:{provider_port}",
        "NO_PROXY": "127.0.0.1,localhost",
        "no_proxy": "127.0.0.1,localhost",
        "TMP": str(temp_dir),
        "TEMP": str(temp_dir),
        "TMPDIR": str(temp_dir),
        "ALBUM_HAVEN_SESSION_DIR": str(session_dir),
    }
    for seam_id in _REQUIRED_POSTGRES_SEAMS:
        environment[f"ALBUM_HAVEN_PERSISTENCE_{seam_id.upper()}"] = "postgres"
    os.environ.update(environment)
    tempfile.tempdir = None
    return library_root


def configure_preloaded_fixture() -> Path:
    fixture_profile = str(os.environ.get("ALBUM_HAVEN_FIXTURE_PROFILE") or "").strip()
    if fixture_profile not in PRELOADED_FIXTURE_PROFILES:
        raise RuntimeError(
            "ALBUM_HAVEN_FIXTURE_PROFILE must select an approved preloaded fixture."
        )
    fixture_root_value = str(os.environ.get("ALBUM_HAVEN_FIXTURE_ROOT") or "").strip()
    media_root_value = str(os.environ.get("ALBUM_HAVEN_MEDIA_ROOT") or "").strip()
    if not fixture_root_value or not media_root_value:
        raise RuntimeError("Preloaded fixture root and media root are required.")
    fixture_root = Path(fixture_root_value).expanduser().resolve(strict=True)
    media_root = Path(media_root_value).expanduser().resolve(strict=True)
    expected_media_root = fixture_root / "media"
    if (
        not fixture_root.is_dir()
        or not media_root.is_dir()
        or media_root != expected_media_root
    ):
        raise RuntimeError(
            "Preloaded fixture media must be the exact media directory under the fixture root."
        )
    os.environ["MUSIC_DIR"] = str(media_root)
    # Preloaded fixtures seed database rows that differ from their files on purpose; a startup
    # catch-up that re-checks the whole root (a drive without a readable journal, like CI's D:)
    # would overwrite them. The watcher still runs; a managed restart may turn the catch-up on.
    os.environ.setdefault("ALBUM_HAVEN_LIBRARY_CHANGE_CATCH_UP", "off")
    return media_root


def rebase_preloaded_fixture_paths(
    database_url: str,
    media_root: Path,
    *,
    connect=None,
) -> None:
    if connect is None:
        import psycopg

        connect = psycopg.connect
    from tests.e2e.support.preloadedFixturePaths import stored_media_root

    new_root = media_root.resolve(strict=False)
    with connect(database_url) as connection:
        old_root = stored_media_root(connection)
        if old_root is None or old_root == new_root:
            return
        params = {
            "old_root": str(old_root),
            "new_root": str(new_root),
            "old_json": json.dumps(str(old_root))[1:-1],
            "new_json": json.dumps(str(new_root))[1:-1],
        }
        connection.execute(
            """
            update library.local_track_files
            set private_path = %(new_root)s || substring(private_path from length(%(old_root)s) + 1)
            where left(private_path, length(%(old_root)s)) = %(old_root)s
            """,
            params,
        )
        connection.execute(
            """
            update library.local_track_files
            set metadata = jsonb_set(
              replace(metadata::text, %(old_json)s, %(new_json)s)::jsonb,
              '{scan_cache,source}',
              to_jsonb('runtime_scan_cache'::text),
              true
            )
            where position(%(old_json)s in metadata::text) > 0
            """,
            params,
        )
        connection.execute(
            """
            update library.local_albums
            set cover_path = %(new_root)s || substring(cover_path from length(%(old_root)s) + 1)
            where left(cover_path, length(%(old_root)s)) = %(old_root)s
            """,
            params,
        )


def persist_preloaded_fixture_library_root(
    database_url: str,
    media_root: Path,
    *,
    connect=None,
) -> None:
    from config import PERSISTENCE_BACKEND_POSTGRES
    from music_app.services.library_roots import (
        library_root_cache_identity,
        load_library_root_settings,
        save_library_root_settings,
    )

    if connect is None:
        import psycopg

        connect = psycopg.connect

    config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": database_url,
        "MUSIC_DIR": media_root,
        "PERSISTENCE_BACKENDS": {"library_roots": PERSISTENCE_BACKEND_POSTGRES},
    }
    current_settings = load_library_root_settings(config)
    current_main_roots = current_settings.get("main_library_roots")
    current_root_id = (
        str(current_main_roots[0].get("id") or "").strip()
        if isinstance(current_main_roots, list)
        and current_main_roots
        and isinstance(current_main_roots[0], dict)
        else ""
    )
    if not current_root_id:
        raise RuntimeError("Preloaded fixture has no persisted main-library root.")

    rebase_preloaded_fixture_paths(database_url, media_root)
    main_root = {**current_main_roots[0], "path": str(media_root), "layout_mode": "artist"}
    # Each write below is skipped when an earlier start of this image already made it (P9-CI-033).
    if main_root != current_main_roots[0]:
        save_library_root_settings(
            config,
            {**current_settings, "main_library_roots": [main_root, *current_main_roots[1:]]},
        )
    with connect(database_url) as connection:
        row = connection.execute(
            """
            with local_library as (
              select library.libraries.id
              from library.libraries
              join app.bootstrap_owners
                on app.bootstrap_owners.account_id = library.libraries.owner_account_id
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                and library.libraries.name = 'Local Library'
                and library.libraries.library_kind = 'local'
            ), updated as (
              update library.libraries
              set metadata = jsonb_set(
                coalesce(library.libraries.metadata, '{}'::jsonb),
                '{scan_cache,library_root_identity}',
                to_jsonb(%(root_identity)s::text),
                true
              )
              from local_library
              where library.libraries.id = local_library.id
                and library.libraries.metadata #>> '{scan_cache,library_root_identity}'
                    is distinct from %(root_identity)s::text
            )
            select id from local_library
            """,
            {"root_identity": library_root_cache_identity(config)},
        ).fetchone()
        if row is None:
            raise RuntimeError("Preloaded fixture has no bootstrap local library.")


# How old a seeded verified miss may be and still stand for this start: far under the app's negative
# cache lifetime, and longer than any functional shard runs.
FUNCTIONAL_COVER_MISS_FRESH_SECONDS = 6 * 60 * 60


def seed_functional_cover_search_cache(
    setup_database_url: str,
    *,
    connect=None,
    updated_at: float | None = None,
    preserve_provider_scenarios: bool = True,
) -> dict[str, float]:
    """Seed verified provider misses so each functional invocation starts independently. Returns each
    seeded key's seed time, which the fake provider's reset writes back (write_functional_cover_misses)."""
    if connect is None:
        try:
            import psycopg
        except ImportError as exc:  # pragma: no cover - exercised by the real launcher
            raise RuntimeError("psycopg is required for the functional cover-cache seed.") from exc
        connect = psycopg.connect

    with connect(setup_database_url) as connection:
        rows = connection.execute(
            """
            select distinct
              cover_queries.artist_name,
              cover_queries.album_title,
              cover_queries.release_year,
              cover_queries.edition
            from (
              select
                library.local_artists.name as artist_name,
                library.local_albums.title as album_title,
                library.local_albums.release_year,
                coalesce(library.local_albums.metadata ->> 'edition', '') as edition
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              join library.local_albums
                on library.local_albums.library_id = library.libraries.id
              join library.local_artists
                on library.local_artists.id = library.local_albums.artist_id
               and library.local_artists.library_id = library.libraries.id
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                and nullif(btrim(library.local_albums.cover_path), '') is null

              union

              select
                library.local_artists.name as artist_name,
                library.local_albums.title as album_title,
                btrim(library.local_track_files.metadata #>> '{scan_cache,file_entry,year}')::integer
                  as release_year,
                coalesce(library.local_albums.metadata ->> 'edition', '') as edition
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              join library.local_albums
                on library.local_albums.library_id = library.libraries.id
              join library.local_artists
                on library.local_artists.id = library.local_albums.artist_id
               and library.local_artists.library_id = library.libraries.id
              join library.local_tracks
                on library.local_tracks.album_id = library.local_albums.id
               and library.local_tracks.library_id = library.libraries.id
              join library.local_track_files
                on library.local_track_files.track_id = library.local_tracks.id
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                and nullif(btrim(library.local_albums.cover_path), '') is null
                and btrim(library.local_track_files.metadata #>> '{scan_cache,file_entry,year}')
                    ~ '^[0-9]{4}$'
            ) as cover_queries
            order by
              cover_queries.artist_name,
              cover_queries.album_title,
              cover_queries.release_year,
              cover_queries.edition
            """
        ).fetchall()

    normalized_rows = [
        (str(row[0]), str(row[1]), int(row[2]) if row[2] is not None else None, str(row[3] or ""))
        for row in rows
    ]
    provider_scenario_albums = {
        ("Mastodon", "Crack The Skye Fixture 07"),
        ("Mastodon", "Crack The Skye Fixture 08"),
    }
    cache_rows = [
        row
        for row in normalized_rows
        if not preserve_provider_scenarios
        or (row[0], row[1]) not in provider_scenario_albums
    ]
    if len(cache_rows) < 12:
        raise RuntimeError(
            "functional-core must expose at least 12 naturally coverless non-provider "
            f"albums before startup; received {len(cache_rows)}."
        )

    from music_app.services.cover_provider_cache import cover_query_key

    seed_time = time.time() if updated_at is None else float(updated_at)
    # Two albums can share one cover query, and so one key: the key folds accents and case, and a case may leave
    # twins behind (FTC-TAGS-033). One miss answers both; in first-seen order, so the write stays deterministic.
    seeded_keys = list(dict.fromkeys(
        cover_query_key(artist, album, edition or None, year) for artist, album, year, edition in cache_rows))
    # A fresh entry is left as it is, so a start on a settled image rewrites nothing (P9-CI-033) and a
    # restart keeps what a case recorded (rememberRecentCoverMissesExcept). Only a plain miss for
    # another edge than this start's automatic pass honours, or one the app recorded itself (its row's
    # time is the write's, not the payload's, so a reset could not write it back), is the seed's to rewrite.
    seeded: dict[str, float] = {}
    stale: dict[str, float] = {}
    with connect(setup_database_url) as connection:
        current = {str(row[0]): (row[1], bool(row[2])) for row in connection.execute(
            _SELECT_FUNCTIONAL_COVER_ENTRIES_SQL, (seeded_keys,),
        ).fetchall()}
        for cache_key in seeded_keys:
            entry, seed_written = current.get(cache_key) or ({}, False)
            seeded_at = entry.get("updated_at")
            fresh = (isinstance(seeded_at, (int, float))
                     and 0 <= seed_time - seeded_at < FUNCTIONAL_COVER_MISS_FRESH_SECONDS)
            if fresh and seed_written and entry == functional_cover_miss(seeded_at):
                seeded[cache_key] = float(seeded_at)
            elif not fresh or (entry.get("missing") is True
                               and set(entry) <= {"updated_at", "missing", "minimum_cover_edge"}):
                seeded[cache_key] = stale[cache_key] = seed_time
        if stale:
            write_functional_cover_misses(connection, stale)
    return seeded


# One row per seeded miss, every column a function of its key and seed time, so a reset that writes the
# same seed rewrites the rows the image froze exactly. The expiry follows the app's own rule.
_WRITE_FUNCTIONAL_COVER_MISSES_SQL = """
    insert into library.cover_provider_cache_entries (cache_key, payload, updated_at, expires_at)
    select entry.cache_key, entry.payload, to_timestamp((entry.payload->>'updated_at')::float8),
           to_timestamp(entry.expires_at)
    from unnest(%s::text[], %s::jsonb[], %s::float8[]) as entry(cache_key, payload, expires_at)
    on conflict (cache_key) do update
      set payload = excluded.payload, updated_at = excluded.updated_at, expires_at = excluded.expires_at
      where (library.cover_provider_cache_entries.payload, library.cover_provider_cache_entries.updated_at,
             library.cover_provider_cache_entries.expires_at)
            is distinct from (excluded.payload, excluded.updated_at, excluded.expires_at)
"""


# The seeded keys' unexpired entries, and whether each row is one the seed's writer wrote.
_SELECT_FUNCTIONAL_COVER_ENTRIES_SQL = """
    select cache_key, payload,
           case when jsonb_typeof(payload->'updated_at') = 'number'
                then updated_at = to_timestamp((payload->>'updated_at')::float8) else false end as seed_written
    from library.cover_provider_cache_entries
    where cache_key = any(%s) and (expires_at is null or expires_at > now())
"""


def functional_cover_miss(updated_at: float) -> dict[str, object]:
    """A seeded "nothing found" that the app's automatic cover pass honours (cover_refresh_jobs._recent_miss)."""
    from music_app.services.cover_refresh_policy import automatic_cover_repair_minimum_edge

    return {"updated_at": updated_at, "missing": True, "minimum_cover_edge": automatic_cover_repair_minimum_edge()}


def write_functional_cover_misses(connection, seeded: dict[str, float]) -> None:
    """Writes the functional seed's provider misses: start-up's seed and the fake provider's reset."""
    from psycopg.types.json import Jsonb

    from music_app.services.cover_provider_cache import _entry_expires_at

    keys = sorted(seeded)
    payloads = [functional_cover_miss(seeded[key]) for key in keys]
    connection.execute(_WRITE_FUNCTIONAL_COVER_MISSES_SQL, (
        keys, [Jsonb(payload) for payload in payloads],
        [_entry_expires_at(key, payload) for key, payload in zip(keys, payloads)],
    ))


def build_preloaded_synthetic_provider_cover_specs(
    media_root: Path,
) -> list[dict[str, Any]]:
    fixture_root = media_root.resolve(strict=True).parent
    contract_path = fixture_root / "loopback" / "cover-responses.json"
    if not contract_path.is_file():
        fixture_profile = str(os.environ.get("ALBUM_HAVEN_FIXTURE_PROFILE") or "").strip()
        if fixture_profile == "functional-core":
            raise RuntimeError(
                "Functional-core provider startup requires its fixture-owned cover response contract."
            )
        cover_root = media_root / "covers" / "approved"
        cover_paths = sorted(
            path.resolve(strict=True)
            for path in cover_root.iterdir()
            if path.is_file() and path.suffix.casefold() in {".jpg", ".jpeg", ".png"}
        ) if cover_root.is_dir() else []
        if len(cover_paths) < 2:
            raise RuntimeError(
                "Preloaded provider startup requires at least two fixture-owned approved covers."
            )
        return [
            {
                "cover_id": f"synthetic-approved-{index + 1}",
                "artist": "Synthetic Fixture Provider",
                "album": f"Approved Cover {index + 1}",
                "year": 2026,
                "width": 1000,
                "height": 1000,
                "staged_path": str(cover_path),
                "other_art_staged_path": str(cover_paths[(index + 1) % len(cover_paths)]),
                "other_art_width": 1000,
                "other_art_height": 1000,
            }
            for index, cover_path in enumerate(cover_paths)
        ]
    try:
        contract = json.loads(contract_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            "Preloaded provider startup requires its fixture-owned cover response contract."
        ) from exc
    if contract.get("schemaVersion") != 1 or not isinstance(contract.get("covers"), list):
        raise RuntimeError("Fixture-owned cover responses must use schema version 1.")

    def resolve_fixture_file(value: object) -> Path:
        portable = PurePosixPath(str(value or "").replace("\\", "/"))
        if portable.is_absolute() or ".." in portable.parts:
            raise RuntimeError("Fixture-owned cover responses contain an unsafe path.")
        resolved = fixture_root.joinpath(*portable.parts).resolve(strict=True)
        if fixture_root != resolved and fixture_root not in resolved.parents:
            raise RuntimeError("Fixture-owned cover responses escape the fixture root.")
        if not resolved.is_file():
            raise RuntimeError("Fixture-owned cover response art must be a regular file.")
        return resolved

    specs: list[dict[str, Any]] = []
    required_keys = {
        "cover_id",
        "artist",
        "album",
        "year",
        "width",
        "height",
        "staged_path",
        "other_art_staged_path",
        "other_art_width",
        "other_art_height",
    }
    for raw_spec in contract["covers"]:
        if not isinstance(raw_spec, dict) or not required_keys.issubset(raw_spec):
            raise RuntimeError("Fixture-owned cover response entry is incomplete.")
        spec = dict(raw_spec)
        spec["staged_path"] = str(resolve_fixture_file(spec["staged_path"]))
        spec["other_art_staged_path"] = str(
            resolve_fixture_file(spec["other_art_staged_path"])
        )
        if spec["staged_path"] == spec["other_art_staged_path"]:
            raise RuntimeError("Fixture-owned cover response requires distinct other art.")
        if spec.get("user_owned_cover_path"):
            spec["user_owned_cover_path"] = str(
                resolve_fixture_file(spec["user_owned_cover_path"])
            )
        specs.append(spec)
    if len(specs) < 2:
        raise RuntimeError(
            "Preloaded provider startup requires at least two fixture-owned cover responses."
        )
    return specs


def persist_fixture_inventory(
    setup_database_url: str,
    library_root: Path,
    file_cache: dict[str, dict[str, object]],
) -> None:
    from config import PERSISTENCE_BACKEND_POSTGRES
    from music_app.services.library_roots import (
        library_root_cache_identity,
        save_library_root_settings,
    )
    from music_app.services.scan_cache_persistence import PostgresScanCacheAdapter

    setup_config: dict[str, object] = {
        "ALBUM_HAVEN_APP_DATABASE_URL": setup_database_url,
        "MUSIC_DIR": library_root.resolve(strict=False),
        "PERSISTENCE_BACKENDS": {
            "library_roots": PERSISTENCE_BACKEND_POSTGRES,
            "scan_cache": PERSISTENCE_BACKEND_POSTGRES,
        },
    }
    save_library_root_settings(
        setup_config,
        {
            "main_library_roots": [
                {
                    "id": "isolated-e2e-root",
                    "path": str(library_root.resolve(strict=False)),
                    "layout_mode": "artist",
                }
            ]
        },
    )
    root_identity = library_root_cache_identity(setup_config)
    PostgresScanCacheAdapter(setup_config).save_snapshot(
        file_cache,
        root_identity,
        time.time(),
    )
    persist_ddt_studio_records_album_year_contract(setup_database_url)
    persist_sparse_album_display_year_contract(setup_database_url)
    persist_tag_split_legacy_album_key_contract(setup_database_url)
    persist_fixture_artist_family_compilation_contract(setup_database_url)
    persist_fixture_album_rating_contract(setup_database_url)
    persist_duplicate_artist_header_contract(setup_database_url)
    persist_legacy_ignored_album_contract(setup_database_url)


def seed_cover_lookup_local_inventory(database_url, library_root):
    import psycopg
    from config import Config, PERSISTENCE_BACKEND_POSTGRES
    from music_app.services.cover_workflow import resolve_album_root_from_track_paths
    from music_app.services.local_cover_inventory import (
        LocalCoverInventoryRepository,
        context_key,
        discover_local_cover_inventory,
    )

    with psycopg.connect(database_url) as connection:
        paths = {row[0] for row in connection.execute(
            """select files.private_path from library.local_track_files files
               join library.local_tracks tracks on tracks.id = files.track_id
               join library.local_albums albums on albums.id = tracks.album_id
               join library.local_artists artists on artists.id = albums.artist_id
               where artists.name = %s and albums.title = %s
               and coalesce((files.metadata #>> '{scan_cache,stale}')::boolean, false) is false""",
            ("Mastodon", "Crack The Skye"),
        )}
    if not paths:
        return
    inventory_config = {
        "ALBUM_HAVEN_APP_DATABASE_URL": database_url,
        "MUSIC_DIR": library_root,
        "PERSISTENCE_BACKENDS": {"library_roots": PERSISTENCE_BACKEND_POSTGRES},
        "IMAGE_EXTENSIONS": Config.IMAGE_EXTENSIONS,
    }
    root = resolve_album_root_from_track_paths(inventory_config, paths)
    if root is None:
        raise RuntimeError("Canonical cover fixture must resolve to an album root before startup")
    repository = LocalCoverInventoryRepository(inventory_config)
    published = repository.get(root)
    current = (
        published and published["available"] and published["complete"] and not published["error"]
        and repository.root_for_tracks(paths) == root
    )
    if current and _published_cover_files_unchanged(published["candidates"], root, inventory_config):
        # An earlier start of this image published this inventory, and its files are byte for byte the same.
        return
    candidates = discover_local_cover_inventory(root, inventory_config)
    if current and published["candidates"] == candidates:
        # An earlier start of this image published exactly this inventory (P9-CI-033).
        return
    pending_before = _pending_relation_marks(database_url)
    repository.request_context(paths, foreground=False)
    repository.publish_context(context_key(paths), 1, root, foreground=False)
    repository.publish(root, 1, candidates)
    # Publishing records the cover's hash on the album row, whose trigger marks the album's relations
    # dirty. On an image with no pending marks (ready) the seed drains the ones it made, through the app's
    # keyed replay, so the app does not start with work its first start may stop before draining (a
    # pending mark frozen into the started image, P9-CI-033). An image that ships pending marks
    # (missing, deploy) keeps them all for the app's first start.
    if not pending_before and _pending_relation_marks(database_url):
        from music_app.services.scoped_relation_projection import ensure_pending_relation_projection_ready

        ensure_pending_relation_projection_ready({"ALBUM_HAVEN_APP_DATABASE_URL": database_url}, keyed_only=True)
        if _pending_relation_marks(database_url):
            raise RuntimeError("The cover inventory seed left pending relation marks after its keyed replay")


def _published_cover_files_unchanged(candidates, root, config):
    """Whether the album folder holds exactly the published cover files, each with its published hash.

    Discovering them again decodes every picture for its signature, about 1.4 s of each start (P9-CI-031). A
    candidate's dimensions and signature derive only from its bytes and the app code, and the app code is part of
    the image's key (functional-golden-image.py, appSha256), so the same bytes keep what the earlier start stored.
    The folder is listed by the app's own lister, from its real spelling as discovery lists it. A disc folder,
    whose listing also takes in its parent's art, always goes the complete way.
    """
    from music_app.services.cover_state import _file_sha256, _iter_local_image_paths
    from music_app.services.cover_workflow import is_disc_like_folder
    from music_app.services.local_cover_inventory import root_key

    real = os.path.realpath(str(root))
    folder = Path(real if root_key(real) == root_key(root) else root)
    if is_disc_like_folder(folder):
        return False
    try:
        listed = {str(path) for path in _iter_local_image_paths(folder, set(config["IMAGE_EXTENSIONS"]))}
        return (
            listed == {str(candidate["path"]) for candidate in candidates}
            and len(listed) == len(candidates)
            and all("picture_signature" in candidate for candidate in candidates)
            and all(_file_sha256(Path(candidate["path"])) == candidate["sha256"] for candidate in candidates)
        )
    except OSError:
        return False


def _pending_relation_marks(database_url):
    import psycopg

    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "select exists (select 1 from library.local_relation_dirty_albums)",
        ).fetchone()[0]


def ensure_provider_storage_policy_cover_spec(
    cover_specs: list[dict[str, object]],
) -> dict[str, object] | None:
    matching_specs = [
        spec
        for spec in cover_specs
        if spec.get("cover_id") == "provider-storage-policy-cover"
    ]
    if len(matching_specs) > 1:
        raise RuntimeError("The provider storage-policy fixture requires exactly one cover spec.")
    if matching_specs:
        return matching_specs[0]
    if not cover_specs:
        return None

    source_spec = dict(cover_specs[2] if len(cover_specs) > 2 else cover_specs[0])
    source_path = Path(str(source_spec["staged_path"]))
    provider_path = source_path.with_name("provider-storage-policy-cover.jpg")
    if not provider_path.is_file():
        from PIL import Image, ImageOps

        with Image.open(source_path) as source_image:
            ImageOps.fit(source_image.convert("RGB"), (900, 900)).save(
                provider_path,
                format="JPEG",
                quality=88,
                optimize=True,
            )
    source_spec.update(
        {
            "cover_id": provider_path.stem,
            "staged_path": str(provider_path),
            "width": 900,
            "height": 900,
            "candidate_fixture_mode": "provider-storage-policy",
        }
    )
    cover_specs.append(source_spec)
    return source_spec


def persist_provider_storage_policy_candidates(
    setup_database_url: str,
    provider_port: int,
    provider_spec: dict[str, object] | None,
    *,
    fixture_profile: str,
) -> None:
    if provider_spec is None:
        raise RuntimeError("The provider storage-policy fixture requires a cover spec.")
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed provider storage-policy candidates."
        ) from exc

    from music_app.services.cover_provider_candidates import (
        CoverCandidate,
        cover_candidate_to_lookup_match,
    )

    cover_id = str(provider_spec["cover_id"])
    image_url = (
        f"http://{_PUBLIC_COVER_FIXTURE_HOST}:{provider_port}"
        f"/apple/artwork/{cover_id}/100x100bb.jpg"
    )
    provider_contracts = (
        ("apple", "Apple Music", "https://music.apple.com/us/album/fixture/10"),
        ("deezer", "Deezer", "https://www.deezer.com/album/10"),
        ("youtube_music", "YouTube Music", "https://music.youtube.com/browse/fixture-10"),
        ("spotify", "Spotify", "https://open.spotify.com/album/fixture10"),
    )
    persisted_candidate_fields = {
        "id",
        "source",
        "source_label",
        "lookup_group",
        "url",
        "thumbnail_url",
        "album_url",
        "width",
        "height",
        "score",
        "artist",
        "album",
        "year",
        "art_kind",
        "art_label",
        "display_only",
    }

    def build_candidates(
        matched_artist: str,
        matched_album: str,
        matched_year: int,
    ) -> list[dict[str, object]]:
        return [
            {
                key: value
                for key, value in cover_candidate_to_lookup_match(
                    CoverCandidate(
                        source=source,
                        url=f"{image_url}?provider={source}",
                        width=900,
                        height=900,
                        score=0.99 - (index * 0.01),
                        matched_artist=matched_artist,
                        matched_album=matched_album,
                        matched_year=matched_year,
                        debug_payload={
                            "source_label": source_label,
                            "thumbnail_url": f"{image_url}?provider={source}",
                            "album_url": album_url,
                            "variant": "isolated-provider-storage-policy",
                        },
                    ),
                    lookup_group="services",
                ).items()
                if key in persisted_candidate_fields
            }
            for index, (source, source_label, album_url) in enumerate(provider_contracts)
        ]

    if fixture_profile == "synthetic-large-library":
        target_artist = DDT_STUDIO_RECORDS_FIXTURE_ARTIST
        target_album = DDT_REMIXES_FIXTURE_ALBUM
        target_year = DDT_REMIXES_FIXTURE_YEAR
    else:
        target_artist = "Mastodon"
        target_album = "Crack The Skye"
        target_year = 2009
    candidates = build_candidates(target_artist, target_album, target_year)

    with psycopg.connect(setup_database_url) as connection:
        # Rewrites the snapshot only when it differs, so a start on an image an earlier start already
        # seeded changes nothing (P9-CI-033); the album count is read apart from the upsert.
        resolved = connection.execute(
            """
            with album as (
                select library.local_albums.id
                from library.local_albums
                join library.local_artists
                  on library.local_artists.id = library.local_albums.artist_id
                where library.local_artists.name = %(artist)s
                  and library.local_albums.title = %(album)s
                  and library.local_albums.release_year = %(year)s
            ),
            upserted as (
                insert into library.local_album_cover_candidate_snapshots (
                    album_id,
                    search_generation,
                    search_kind,
                    status,
                    revision,
                    candidates,
                    best_candidate_id,
                    started_at,
                    updated_at,
                    finished_at
                )
                select
                    album.id,
                    '00000000-0000-0000-0000-000000000010'::uuid,
                    'manual',
                    'completed',
                    1,
                    %(candidates)s::jsonb,
                    %(best)s,
                    now(),
                    now(),
                    now()
                from album
                on conflict (album_id) do update
                set candidates = excluded.candidates,
                    best_candidate_id = excluded.best_candidate_id,
                    revision = excluded.revision,
                    status = excluded.status,
                    updated_at = excluded.updated_at,
                    finished_at = excluded.finished_at
                where (
                    library.local_album_cover_candidate_snapshots.candidates,
                    library.local_album_cover_candidate_snapshots.best_candidate_id,
                    library.local_album_cover_candidate_snapshots.revision,
                    library.local_album_cover_candidate_snapshots.status
                ) is distinct from (
                    excluded.candidates, excluded.best_candidate_id, excluded.revision, excluded.status
                )
                returning 1
            )
            select count(*) from album
            """,
            {
                "candidates": json.dumps(candidates),
                "best": candidates[0]["id"],
                "artist": target_artist,
                "album": target_album,
                "year": target_year,
            },
        ).fetchone()[0]
    if resolved != 1:
        raise RuntimeError(
            "The provider storage-policy fixture must resolve "
            f"1 owned local album; resolved {resolved}."
        )


def persist_legacy_ignored_album_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the legacy ignored-album fixture."
        ) from exc

    with psycopg.connect(setup_database_url) as connection:
        result = connection.execute(
            """
            with bootstrap_context as (
              select library.libraries.id as library_id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            ), fixture_files as (
              select
                bootstrap_context.library_id,
                library.local_track_files.private_path || '::album' as repair_key
              from bootstrap_context
              join library.local_albums
                on library.local_albums.library_id = bootstrap_context.library_id
               and library.local_albums.title = %s
               and library.local_albums.release_year = %s
              join library.local_tracks
                on library.local_tracks.album_id = library.local_albums.id
               and library.local_tracks.library_id = bootstrap_context.library_id
              join library.local_track_files
                on library.local_track_files.track_id = library.local_tracks.id
               and coalesce(
                 (library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean,
                 false
               ) is false
            )
            insert into library.ignored_repairs (library_id, repair_key, metadata)
            select
              fixture_files.library_id,
              fixture_files.repair_key,
              '{"source":"isolated_e2e_legacy_album_ignore"}'::jsonb
            from fixture_files
            on conflict (library_id, repair_key) do nothing;
            """,
            (
                PROBLEMATIC_LEGACY_IGNORED_ALBUM,
                PROBLEMATIC_LEGACY_IGNORED_YEAR,
            ),
        )
        if result.rowcount != PROBLEMATIC_LEGACY_IGNORED_TRACK_COUNT:
            raise RuntimeError(
                "The legacy ignored-album fixture must seed one rule per track, "
                f"seeded {result.rowcount}."
            )

        partial_result = connection.execute(
            """
            with bootstrap_context as (
              select library.libraries.id as library_id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            ), fixture_files as (
              select
                bootstrap_context.library_id,
                library.local_track_files.private_path || '::album' as repair_key
              from bootstrap_context
              join library.local_tracks
                on library.local_tracks.library_id = bootstrap_context.library_id
              join library.local_track_files
                on library.local_track_files.track_id = library.local_tracks.id
               and library.local_track_files.private_path like %s
               and coalesce(
                 (library.local_track_files.metadata #>> '{scan_cache,stale}')::boolean,
                 false
               ) is false
              order by library.local_track_files.private_path
              limit %s
            )
            insert into library.ignored_repairs (library_id, repair_key, metadata)
            select
              fixture_files.library_id,
              fixture_files.repair_key,
              '{"source":"isolated_e2e_partial_legacy_album_ignore"}'::jsonb
            from fixture_files
            on conflict (library_id, repair_key) do nothing;
            """,
            (
                f"%{PROBLEMATIC_PARTIAL_LEGACY_IGNORED_ALBUM}%",
                PROBLEMATIC_PARTIAL_LEGACY_IGNORED_TRACK_COUNT,
            ),
        )
        if partial_result.rowcount != PROBLEMATIC_PARTIAL_LEGACY_IGNORED_TRACK_COUNT:
            raise RuntimeError(
                "The partial legacy ignored-album fixture must omit at least one track, "
                f"seeded {partial_result.rowcount}."
            )


def _rekey_fixture_albums(connection, *, album_filter: str, new_key: str, params: dict, extra_set: str = "") -> int:
    """Re-key fixture albums and move their app ratings with them, in one statement:
    publication seeds tag ratings, and album_ratings has no ON UPDATE CASCADE.
    Returns the number of albums re-keyed."""
    extra = f",\n              {extra_set}" if extra_set else ""
    return connection.execute(
        f"""
        with album as (
          select id, library_id, album_key from library.local_albums where {album_filter}
        ), ratings as (
          delete from app.album_ratings
          using album
          where app.album_ratings.library_id = album.library_id
            and app.album_ratings.album_key = album.album_key
          returning app.album_ratings.*
        ), renamed as (
          update library.local_albums
          set album_key = {new_key}{extra}
          from album
          where library.local_albums.id = album.id
          returning library.local_albums.id, library.local_albums.album_key
        ), moved as (
          insert into app.album_ratings (
            account_id, library_id, album_key, rating, provenance, created_at, updated_at, metadata
          )
          select ratings.account_id, ratings.library_id, renamed.album_key, ratings.rating,
                 ratings.provenance, ratings.created_at, ratings.updated_at, ratings.metadata
          from ratings
          join album on album.library_id = ratings.library_id and album.album_key = ratings.album_key
          join renamed on renamed.id = album.id
          returning 1
        )
        select count(*) from renamed;
        """,
        params,
    ).fetchone()[0]


def persist_ddt_studio_records_album_year_contract(
    setup_database_url: str,
) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the DDT Studio Records fixture."
        ) from exc

    with psycopg.connect(setup_database_url) as connection:
        renamed = _rekey_fixture_albums(
            connection,
            album_filter="library.local_albums.title = %(title)s",
            new_key="lower(%(artist)s::text) || '::' || lower(%(title)s::text)",
            extra_set="""release_year = %(year)s,
              metadata = jsonb_set(library.local_albums.metadata, '{release_date}',
                                   to_jsonb(%(release_date)s::text), true)""",
            params={
                "artist": DDT_STUDIO_RECORDS_PERSISTED_ALBUM_ARTIST,
                "title": DDT_STUDIO_RECORDS_FIXTURE_ALBUM,
                "year": DDT_STUDIO_RECORDS_FIXTURE_YEAR,
                "release_date": f"{DDT_STUDIO_RECORDS_FIXTURE_YEAR}-01-01",
            },
        )
        if renamed != 1:
            raise RuntimeError(
                "The DDT Studio Records fixture must update exactly one persisted "
                f"album year, updated {renamed}."
            )


def persist_sparse_album_display_year_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the sparse album-edit fixture."
        ) from exc

    with psycopg.connect(setup_database_url) as connection:
        result = connection.execute(
            """
            update library.local_albums
            set
              release_year = %s,
              metadata = jsonb_set(
                library.local_albums.metadata,
                '{release_date}',
                to_jsonb(%s::text),
                true
              )
            where library.local_albums.title = %s;
            """,
            (
                TAG_SPARSE_ALBUM_FIXTURE_DISPLAY_YEAR,
                f"{TAG_SPARSE_ALBUM_FIXTURE_DISPLAY_YEAR}-01-01",
                TAG_SPARSE_ALBUM_FIXTURE_ALBUM,
            ),
        )
        if result.rowcount != 1:
            raise RuntimeError(
                "The sparse album-edit fixture must update exactly one album display year, "
                f"updated {result.rowcount}."
            )


def persist_tag_split_legacy_album_key_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the legacy album-key fixture."
        ) from exc

    with psycopg.connect(setup_database_url) as connection:
        renamed = _rekey_fixture_albums(
            connection,
            album_filter="library.local_albums.title = %(title)s and library.local_albums.release_year = %(year)s",
            new_key="lower(%(artist)s::text) || '::' || lower(%(title)s::text)",
            params={"artist": TAG_RENAME_FIXTURE_ARTIST, "title": TAG_SPLIT_FIXTURE_ALBUM, "year": TAG_RENAME_FIXTURE_YEAR},
        )
        if renamed != 1:
            raise RuntimeError(
                "The selected-track split fixture must seed exactly one legacy "
                f"album key, updated {renamed}."
            )


def persist_fixture_artist_family_compilation_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the compilation-family fixture."
        ) from exc

    fixture_state = (
        (COMPILATION_FAMILY_ALBUM, True),
        (CONTROL_FAMILY_ALBUM, False),
        (SOUNDTRACK_FAMILY_ALBUM, False),
    )
    with psycopg.connect(setup_database_url) as connection:
        for album_title, is_compilation in fixture_state:
            result = connection.execute(
                """
                update library.local_albums
                set metadata = jsonb_set(
                  library.local_albums.metadata,
                  '{is_compilation}',
                  to_jsonb(%s::boolean),
                  true
                )
                where library.local_albums.title = %s;
                """,
                (is_compilation, album_title),
            )
            if result.rowcount != 1:
                raise RuntimeError(
                    "The isolated E2E artist-family fixture must update exactly one "
                    f"{album_title!r} album, updated {result.rowcount}."
                )

        rows = connection.execute(
            """
            select
              library.local_albums.title,
              library.local_albums.metadata ->> 'album_artist' as album_artist,
              lower(btrim(coalesce(
                library.local_albums.metadata ->> 'is_compilation',
                'false'
              ))) in ('true', 't', 'yes', 'y', 'on', '1') as is_compilation,
              coalesce(array_agg(
                distinct library.local_artists.name
                order by library.local_artists.name
              ) filter (
                where library.local_album_featured_artists.featured_kind = 'owner'
              ), array[]::text[]) as owner_artists,
              coalesce(array_agg(
                distinct library.local_artists.name
                order by library.local_artists.name
              ) filter (
                where library.local_album_featured_artists.featured_kind <> 'owner'
              ), array[]::text[]) as member_artists
            from library.local_albums
            join library.local_album_featured_artists
              on library.local_album_featured_artists.library_id =
                   library.local_albums.library_id
             and library.local_album_featured_artists.album_id =
                   library.local_albums.id
            join library.local_artists
              on library.local_artists.id =
                   library.local_album_featured_artists.artist_id
            where library.local_albums.title in (%s, %s, %s)
            group by library.local_albums.id, library.local_albums.title
            order by library.local_albums.title;
            """,
            (COMPILATION_FAMILY_ALBUM, CONTROL_FAMILY_ALBUM, SOUNDTRACK_FAMILY_ALBUM),
        ).fetchall()

        actual_contract = {
            str(title): {
                "album_artist": str(album_artist or ""),
                "is_compilation": bool(is_compilation),
                "owner_artists": tuple(str(artist) for artist in owner_artists),
                "member_artists": tuple(str(artist) for artist in member_artists),
            }
            for (
                title,
                album_artist,
                is_compilation,
                owner_artists,
                member_artists,
            ) in rows
        }
        expected_contract = {
            COMPILATION_FAMILY_ALBUM: {
                "album_artist": COMPILATION_FAMILY_SOURCE_ARTIST,
                "is_compilation": True,
                "owner_artists": (COMPILATION_FAMILY_SOURCE_ARTIST,),
                "member_artists": tuple(sorted(COMPILATION_FAMILY_MEMBERS[1:])),
            },
            CONTROL_FAMILY_ALBUM: {
                "album_artist": CONTROL_FAMILY_SOURCE_ARTIST,
                "is_compilation": False,
                "owner_artists": (CONTROL_FAMILY_SOURCE_ARTIST,),
                "member_artists": tuple(sorted(CONTROL_FAMILY_MEMBERS[1:])),
            },
            SOUNDTRACK_FAMILY_ALBUM: {
                "album_artist": SOUNDTRACK_FAMILY_SOURCE_ARTIST,
                "is_compilation": False,
                "owner_artists": (SOUNDTRACK_FAMILY_SOURCE_ARTIST,),
                "member_artists": tuple(sorted(SOUNDTRACK_FAMILY_MEMBERS[1:])),
            },
        }
        if actual_contract != expected_contract:
            raise RuntimeError(
                "The isolated E2E artist-family rows do not match the required normal "
                f"Postgres contract: {actual_contract!r}"
            )


def persist_duplicate_artist_header_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "psycopg is required to seed the duplicate artist-header fixture."
        ) from exc

    with psycopg.connect(setup_database_url) as connection:
        result = connection.execute(
            """
            with target_album as (
              select id, library_id
              from library.local_albums
              where title = %(album)s
                and release_year = %(year)s
              limit 1
            ),
            raw_artist as (
              insert into library.local_artists (
                library_id, artist_key, name, sort_name, metadata
              )
              select
                target_album.library_id,
                %(raw_artist_key)s,
                %(raw_artist)s,
                %(raw_artist_sort)s,
                '{"source":"isolated_legacy_collision_fixture"}'::jsonb
              from target_album
              on conflict (library_id, artist_key) do update
                set name = excluded.name,
                    sort_name = excluded.sort_name,
                    last_seen_at = now(),
                    metadata = library.local_artists.metadata || excluded.metadata
              returning id
            )
            update library.local_albums
            set artist_id = (select id from raw_artist),
                metadata = library.local_albums.metadata || jsonb_build_object(
                  'album_artist', %(raw_artist)s::text,
                  'artists', %(track_artists)s::jsonb
                )
            where library.local_albums.id = (select id from target_album);
            """,
            {
                "album": SNOW_WHITE_ALBUM,
                "year": SNOW_WHITE_YEAR,
                "raw_artist_key": SNOW_WHITE_RAW_ARTIST.casefold(),
                "raw_artist": SNOW_WHITE_RAW_ARTIST,
                "raw_artist_sort": SNOW_WHITE_RAW_ARTIST.casefold(),
                "track_artists": json.dumps(SNOW_WHITE_TRACK_ARTISTS),
            },
        )
        if result.rowcount != 1:
            raise RuntimeError(
                "The isolated E2E duplicate artist-header fixture must update exactly "
                f"one album, updated {result.rowcount}."
            )
        connection.execute(
            """
            insert into library.local_album_featured_artists (
              library_id, album_id, artist_id, featured_kind, metadata
            )
            select
              library.local_albums.library_id,
              library.local_albums.id,
              library.local_artists.id,
              'owner',
              '{"source":"isolated_legacy_collision_fixture"}'::jsonb
            from library.local_albums
            join library.local_artists
              on library.local_artists.library_id = library.local_albums.library_id
             and library.local_artists.artist_key = %(raw_artist_key)s
            where library.local_albums.title = %(album)s
              and library.local_albums.release_year = %(year)s
            on conflict (library_id, album_id, artist_id, featured_kind) do update
              set last_seen_at = now(),
                  metadata = library.local_album_featured_artists.metadata
                             || excluded.metadata;
            """,
            {
                "raw_artist_key": SNOW_WHITE_RAW_ARTIST.casefold(),
                "album": SNOW_WHITE_ALBUM,
                "year": SNOW_WHITE_YEAR,
            },
        )


def persist_fixture_album_rating_contract(setup_database_url: str) -> None:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("psycopg is required to seed isolated E2E album ratings.") from exc

    fixture_by_role = {
        role: {"album": album, "tag_rating": tag_rating}
        for role, album, tag_rating in RATING_FIXTURES
    }
    with psycopg.connect(setup_database_url) as connection:
        for role, fixture in fixture_by_role.items():
            album = str(fixture["album"])
            if role == "absent":
                connection.execute(
                    """
                    update library.local_albums
                    set metadata = library.local_albums.metadata - 'tag_album_rating' - 'tag_album_rating_source'
                    from library.local_artists
                    where library.local_artists.id = library.local_albums.artist_id
                      and library.local_artists.name = %s
                      and library.local_albums.title = %s;
                    """,
                    (RATING_FIXTURE_ARTIST, album),
                )
                continue
            connection.execute(
                """
                update library.local_albums
                set metadata = library.local_albums.metadata || jsonb_build_object(
                  'tag_album_rating', %s::jsonb,
                  'tag_album_rating_source', 'file_tag'
                )
                from library.local_artists
                where library.local_artists.id = library.local_albums.artist_id
                  and library.local_artists.name = %s
                  and library.local_albums.title = %s;
                """,
                (json.dumps(fixture["tag_rating"]), RATING_FIXTURE_ARTIST, album),
            )

        excluded_albums = [
            str(fixture_by_role[role]["album"])
            for role in ("numeric_authority", "cleared_authority", "import_candidate")
        ]
        connection.execute(
            """
            with bootstrap_context as (
              select
                app.bootstrap_owners.account_id,
                library.libraries.id as library_id
              from app.bootstrap_owners
              join library.libraries
                on library.libraries.owner_account_id = app.bootstrap_owners.account_id
               and library.libraries.name = 'Local Library'
               and library.libraries.library_kind = 'local'
              where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
              limit 1
            ), valid_tag_ratings as (
              select
                bootstrap_context.account_id,
                bootstrap_context.library_id,
                library.local_albums.album_key,
                (library.local_albums.metadata ->> 'tag_album_rating')::smallint as rating
              from bootstrap_context
              join library.local_albums
                on library.local_albums.library_id = bootstrap_context.library_id
              where library.local_albums.title <> all(%s::text[])
                and case
                  when jsonb_typeof(library.local_albums.metadata -> 'tag_album_rating') = 'number'
                    and (library.local_albums.metadata ->> 'tag_album_rating') ~ '^[0-9]+$'
                    then (library.local_albums.metadata ->> 'tag_album_rating')::numeric between 1 and 10
                  else false
                end
            )
            insert into app.album_ratings (
              account_id, library_id, album_key, rating, provenance, metadata
            )
            select
              account_id,
              library_id,
              album_key,
              rating,
              'e2e_fixture',
              jsonb_build_object('source', 'e2e_fixture')
            from valid_tag_ratings
            on conflict (account_id, library_id, album_key) do nothing;
            """,
            (excluded_albums,),
        )
        for role, rating in (("numeric_authority", 8), ("cleared_authority", None)):
            connection.execute(
                """
                with bootstrap_context as (
                  select
                    app.bootstrap_owners.account_id,
                    library.libraries.id as library_id
                  from app.bootstrap_owners
                  join library.libraries
                    on library.libraries.owner_account_id = app.bootstrap_owners.account_id
                   and library.libraries.name = 'Local Library'
                   and library.libraries.library_kind = 'local'
                  where app.bootstrap_owners.owner_key = 'local-bootstrap-owner'
                  limit 1
                )
                insert into app.album_ratings (
                  account_id, library_id, album_key, rating, provenance, metadata
                )
                select
                  bootstrap_context.account_id,
                  bootstrap_context.library_id,
                  library.local_albums.album_key,
                  %s,
                  'e2e_fixture',
                  jsonb_build_object('source', 'e2e_fixture')
                from bootstrap_context
                join library.local_albums
                  on library.local_albums.library_id = bootstrap_context.library_id
                join library.local_artists
                  on library.local_artists.id = library.local_albums.artist_id
                where library.local_artists.name = %s
                  and library.local_albums.title = %s
                on conflict (account_id, library_id, album_key) do nothing;
                """,
                (rating, RATING_FIXTURE_ARTIST, fixture_by_role[role]["album"]),
            )


def materialize_rating_scan_discovery_track(
    library_root: Path,
    playable_loop_source: Path,
) -> Path:
    try:
        from mutagen.id3 import ID3, ID3NoHeaderError, TALB, TDRC, TIT2, TPE1, TPE2, TRCK, TXXX
    except ImportError as exc:
        raise RuntimeError("Mutagen is required to build the isolated rating scan fixture.") from exc

    album_dir = library_root / RATING_FIXTURE_ARTIST / RATING_SCAN_DISCOVERY_ALBUM
    album_dir.mkdir(parents=True, exist_ok=True)
    track_path = album_dir / f"01 - {RATING_SCAN_DISCOVERY_TRACK}.mp3"
    shutil.copyfile(playable_loop_source, track_path)
    try:
        tags = ID3(track_path)
    except ID3NoHeaderError:
        tags = ID3()
    for frame_id in ("TALB", "TDRC", "TIT2", "TPE1", "TPE2", "TRCK", "TXXX:Album Rating"):
        tags.delall(frame_id)
    tags.add(TALB(encoding=3, text=[RATING_SCAN_DISCOVERY_ALBUM]))
    tags.add(TDRC(encoding=3, text=[str(RATING_FIXTURE_YEAR)]))
    tags.add(TIT2(encoding=3, text=[RATING_SCAN_DISCOVERY_TRACK]))
    tags.add(TPE1(encoding=3, text=[RATING_FIXTURE_ARTIST]))
    tags.add(TPE2(encoding=3, text=[RATING_FIXTURE_ARTIST]))
    tags.add(TRCK(encoding=3, text=["1"]))
    tags.add(TXXX(encoding=3, desc="Album Rating", text=[str(RATING_SCAN_DISCOVERY_VALUE)]))
    tags.save(track_path)
    return track_path


def _normalize_provider_query(value: object) -> str:
    normalized = unicodedata.normalize("NFKD", str(value or "")).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in normalized).split())


def _fixture_jpeg_derivative(
    source_path: Path,
    *,
    width: int,
    height: int,
    derivative_root: Path | None = None,
) -> tuple[Path, str]:
    source_sha256 = hashlib.sha256(source_path.read_bytes()).hexdigest()
    if derivative_root is None:
        derivative_path = source_path.with_name(
            f"{source_path.stem}-{source_sha256[:16]}-{width}x{height}.jpg"
        )
    else:
        derivative_root.mkdir(parents=True, exist_ok=True)
        derivative_path = derivative_root / f"{source_sha256[:16]}-{width}x{height}.jpg"
    if derivative_path.is_file():
        return derivative_path, source_sha256

    rendered_path = _render_cached_jpeg_derivative(
        source_path,
        source_sha256=source_sha256,
        width=width,
        height=height,
    )
    if rendered_path is None:
        return source_path, source_sha256
    try:
        os.link(rendered_path, derivative_path)
    except OSError:
        shutil.copyfile(rendered_path, derivative_path)
    return derivative_path, source_sha256


def _fixture_artwork_cache_root() -> Path:
    """A folder that outlives each run: the wrapper gives every run a TEMP of its own (for Chrome's
    crash reporters), so the cache sits in the job's RUNNER_TEMP, or the user's own temp folder."""
    job_root = os.environ.get("RUNNER_TEMP") or (
        str(Path(os.environ["LOCALAPPDATA"]) / "Temp") if os.environ.get("LOCALAPPDATA") else ""
    )
    return Path(job_root or tempfile.gettempdir()) / _ARTWORK_CACHE_DIRECTORY


def _render_cached_jpeg_derivative(
    source_path: Path,
    *,
    source_sha256: str,
    width: int,
    height: int,
) -> Path | None:
    """Render a resized JPEG once per machine; None when the source already has that size.

    The cache is keyed by the source's content hash and the size, and a rendering is
    published with an atomic rename, so concurrent attempts share it safely. Each
    attempt still links or copies it into the derivative root it owns.
    """
    cache_root = _fixture_artwork_cache_root()
    cache_root.mkdir(parents=True, exist_ok=True)
    cached_path = cache_root / f"{source_sha256}-{width}x{height}.jpg"
    if cached_path.is_file():
        return cached_path

    from PIL import Image

    pending_path = cache_root / f"{cached_path.stem}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with Image.open(source_path) as source_image:
            if source_image.size == (width, height):
                return None
            derivative_image = source_image.convert("RGB").resize(
                (width, height),
                Image.Resampling.LANCZOS,
            )
    except OSError:
        shutil.copyfile(source_path, pending_path)
    else:
        try:
            derivative_image.save(pending_path, format="JPEG", quality=95)
        except BaseException:
            pending_path.unlink(missing_ok=True)
            raise
        finally:
            derivative_image.close()
    try:
        os.replace(pending_path, cached_path)
    except OSError:
        # Another attempt published the same rendering first and a reader holds it open.
        pending_path.unlink(missing_ok=True)
        if not cached_path.is_file():
            raise
    return cached_path


def _prepare_provider_artwork_spec(
    spec: dict[str, Any],
    *,
    derivative_root: Path | None = None,
) -> dict[str, Any]:
    source_path = Path(str(spec.get("staged_path") or "")).resolve(strict=True)
    width = int(spec.get("width") or 0)
    height = int(spec.get("height") or 0)
    if width <= 0 or height <= 0:
        raise RuntimeError("Provider artwork fixtures require positive declared dimensions.")
    prepared_path, source_sha256 = _fixture_jpeg_derivative(
        source_path,
        width=width,
        height=height,
        derivative_root=derivative_root,
    )
    prepared = {**spec, "staged_path": str(prepared_path)}
    prepared.setdefault("original_source_sha256", source_sha256)
    return prepared


def _cover_matching_derivative(
    source_path: Path,
    *,
    derivative_root: Path | None = None,
) -> tuple[Path, str]:
    return _fixture_jpeg_derivative(
        source_path,
        width=4518,
        height=4518,
        derivative_root=derivative_root,
    )


def _cover_matching_provider_specs(
    cover_specs: list[dict[str, Any]],
    *,
    derivative_root: Path | None = None,
) -> list[dict[str, Any]]:
    if len(cover_specs) < 2:
        return []
    larger_source = cover_specs[0]
    smaller_source = cover_specs[1]
    derivative_path, original_source_sha256 = _cover_matching_derivative(
        Path(str(larger_source.get("staged_path") or "")),
        derivative_root=derivative_root,
    )
    accepted_source = {
        **smaller_source,
        "staged_path": str(derivative_path),
        "original_source_sha256": original_source_sha256,
    }

    def build_spec(
        source: dict[str, Any],
        *,
        cover_id: str,
        artist: str,
        album: str,
        width: int,
        height: int,
        fixture_role: str,
    ) -> dict[str, Any]:
        return {
            **source,
            "cover_id": cover_id,
            "artist": artist,
            "album": album,
            "year": COVER_MATCHING_YEAR,
            "width": width,
            "height": height,
            "fixture_role": fixture_role,
        }

    return [
        build_spec(
            accepted_source,
            cover_id="metallica-kill-em-all-base",
            artist=COVER_MATCHING_ARTIST,
            album='Kill "Em" All',
            width=1000,
            height=1000,
            fixture_role="base",
        ),
        build_spec(
            accepted_source,
            cover_id="metallica-kill-em-all-deluxe",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em All (Deluxe Edition)",
            width=1400,
            height=1400,
            fixture_role="deluxe",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-remastered",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em All (Remastered)",
            width=3700,
            height=3700,
            fixture_role="false-remastered-version",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-single",
            artist=COVER_MATCHING_ARTIST,
            album='Kill "Em" All (feat. Discrepancies) - Single',
            width=3600,
            height=3600,
            fixture_role="false-single-feature",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-tribute",
            artist="Metallica Tribute Band",
            album="Kill 'Em All",
            width=3400,
            height=3400,
            fixture_role="false-tribute-artist",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-remix",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em All - Remixed",
            width=3200,
            height=3200,
            fixture_role="false-remix",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-truncated-title",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em",
            width=4300,
            height=4300,
            fixture_role="false-truncated-title",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-sequence-title",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em All II",
            width=4400,
            height=4400,
            fixture_role="false-sequence-title",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-featuring",
            artist=COVER_MATCHING_ARTIST,
            album="Kill 'Em All (Featuring Discrepancies)",
            width=3300,
            height=3300,
            fixture_role="false-album-identity-featuring",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-other-band",
            artist="Megadeth",
            album="Kill 'Em All",
            width=3000,
            height=3000,
            fixture_role="false-other-band",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-featured-artist",
            artist="Metallica feat. Discrepancies",
            album="Kill 'Em All",
            width=4200,
            height=4200,
            fixture_role="false-artist-identity-featured",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-collaboration-artist",
            artist="Metallica & Discrepancies",
            album="Kill 'Em All",
            width=4100,
            height=4100,
            fixture_role="false-artist-identity-collaboration",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-orchestra",
            artist="Metallica Orchestra",
            album="Kill 'Em All",
            width=4000,
            height=4000,
            fixture_role="false-artist-identity-orchestra",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-experience",
            artist="Metallica Experience",
            album="Kill 'Em All",
            width=3900,
            height=3900,
            fixture_role="false-artist-identity-experience",
        ),
        build_spec(
            larger_source,
            cover_id="metallica-kill-em-all-false-project",
            artist="The Metallica Project",
            album="Kill 'Em All",
            width=3800,
            height=3800,
            fixture_role="false-artist-identity-project",
        ),
    ]


class _ProviderFixtureServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        port: int,
        cover_specs: list[dict[str, Any]],
        *,
        cover_cache_database_url: str | None = None,
        cover_cache_seeded: dict[str, float] | None = None,
        derivative_root: Path | None = None,
        itunes_search_delay_seconds: float = 0,
    ) -> None:
        def prepare_provider_artwork_spec(spec: dict[str, Any]) -> dict[str, Any]:
            if derivative_root is None:
                return _prepare_provider_artwork_spec(spec)
            return _prepare_provider_artwork_spec(
                spec,
                derivative_root=derivative_root,
            )

        self.cover_lookup_matching_specs = [
            prepare_provider_artwork_spec(spec)
            if str(spec.get("fixture_role") or "") in {"base", "deluxe"}
            else spec
            for spec in _cover_matching_provider_specs(
                cover_specs,
                derivative_root=derivative_root,
            )
        ]
        self.cover_lookup_automatic_candidate_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "automatic-candidate-primary",
            "artist": "Mastodon",
            "album": "Crack The Skye Fixture 08",
            "year": 2009,
            "width": 1800,
            "height": 1800,
            "candidate_fixture_mode": "automatic-candidate",
        })
        # FTC-COVERS-046: a candidate for the watched album that is split while its search is held.
        self.cover_lookup_split_chooser_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "watcher-split-chooser-candidate",
            "artist": "Watcher Split Chooser Artist",
            "album": "Watcher Split Chooser Album",
            "year": 2009,
            "width": 2000,
            "height": 2000,
        })
        # FTC-COVERS-018: the first acceptable candidate for a new album the watcher finds.
        self.cover_lookup_watcher_first_acceptable_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "watcher-first-acceptable-primary",
            "artist": "Watcher First Acceptable Artist",
            "album": "Watcher First Acceptable Album",
            "year": 2008,
            "width": 1800,
            "height": 1800,
            "candidate_fixture_mode": "watcher-first-acceptable",
        })
        self.cover_lookup_watcher_candidate_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "watcher-automatic-candidate",
            "artist": "Watcher Automatic Cover Artist",
            "album": "Watcher Automatic Cover Album",
            "year": 2006,
            "width": 2000,
            "height": 2000,
            "candidate_fixture_mode": "watcher-automatic-candidate",
        })
        neutral_user_cover_source = cover_specs[1] if len(cover_specs) > 1 else cover_specs[0]
        neutral_user_cover_source_path = Path(
            str(
                neutral_user_cover_source.get("user_owned_cover_path")
                or neutral_user_cover_source.get("staged_path")
                or ""
            )
        )
        neutral_user_cover_path, neutral_user_cover_source_sha256 = (
            _fixture_jpeg_derivative(
                neutral_user_cover_source_path,
                width=600,
                height=600,
                derivative_root=derivative_root,
            )
        )
        self.cover_lookup_neutral_user_cover_spec = prepare_provider_artwork_spec({
            **dict(neutral_user_cover_source),
            "staged_path": str(neutral_user_cover_path),
            "original_source_sha256": neutral_user_cover_source_sha256,
            "cover_id": "automatic-coverless-neutral",
            "artist": "Mastodon",
            "album": "Crack The Skye Fixture 09",
            "year": 2009,
            "width": 600,
            "height": 600,
            "candidate_fixture_mode": "automatic-coverless-neutral",
        })
        self.cover_lookup_user_improvement_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "user-owned-improvement-primary",
            "artist": "Mastodon",
            "album": "Crack The Skye Fixture 09",
            "year": 2009,
            "width": 4000,
            "height": 4000,
            "candidate_fixture_mode": "user-owned-improvement",
        })
        self.cover_lookup_owned_album_targets = []
        same_art_source = dict(cover_specs[1] if len(cover_specs) > 1 else cover_specs[0])
        self.cover_lookup_same_art_improvement_spec = prepare_provider_artwork_spec({
            **same_art_source,
            "cover_id": "user-owned-same-art-improvement",
            "artist": "Mastodon",
            "album": "Crack The Skye Fixture 09",
            "year": 2009,
            "width": 3000,
            "height": 3000,
            "fixture_role": "base",
            "candidate_fixture_mode": "same-art-improvement",
        })
        alternate_source = dict(cover_specs[3] if len(cover_specs) > 3 else cover_specs[-1])
        self.cover_lookup_alternate_improvement_spec = prepare_provider_artwork_spec({
            **alternate_source,
            "cover_id": "automatic-improvement-alternate",
            "artist": "Mastodon",
            "album": "Crack The Skye Fixture 09",
            "year": 2009,
            "width": 4000,
            "height": 4000,
            "fixture_role": "base",
            "candidate_fixture_mode": "alternate-improvement",
        })
        self.cover_lookup_artist_conjunction_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "cover_id": "morse-cover-to-cover-conjunction",
            "artist": "Neal Morse The Resonance",
            "album": COVER_LOOKUP_CONJUNCTION_ALBUM,
            "year": COVER_LOOKUP_CONJUNCTION_YEAR,
            "width": 1800,
            "height": 1800,
            "candidate_fixture_mode": "artist-conjunction",
        })
        split_source_root = derivative_root or Path(str(cover_specs[0]["staged_path"])).parent
        split_source_root.mkdir(parents=True, exist_ok=True)
        split_source_path = split_source_root / "ddt-studio-recordings-split-source.jpg"
        split_other_art_path = split_source_root / "ddt-studio-recordings-split-other.jpg"
        from PIL import Image

        split_source = Image.new("RGB", (96, 96), (15, 28, 47))
        try:
            split_source.paste((198, 53, 39), (0, 0, 48, 48))
            split_source.paste((242, 183, 5), (48, 0, 96, 48))
            split_source.paste((28, 148, 96), (0, 48, 48, 96))
            split_source.paste((54, 93, 173), (48, 48, 96, 96))
            split_source.save(split_source_path, format="JPEG", quality=95)
            split_other_art = split_source.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            try:
                split_other_art.save(split_other_art_path, format="JPEG", quality=95)
            finally:
                split_other_art.close()
        finally:
            split_source.close()
        self.cover_lookup_split_identity_spec = prepare_provider_artwork_spec({
            **dict(cover_specs[0]),
            "staged_path": str(split_source_path),
            "other_art_staged_path": str(split_other_art_path),
            "cover_id": "ddt-studio-recordings-split",
            "artist": "ДДТ",
            "album": "Студийные записи",
            "year": 1999,
            "width": 1600,
            "height": 1600,
            "candidate_fixture_mode": "split-identity",
        })
        self.cover_lookup_selection_concurrency_specs = [
            prepare_provider_artwork_spec({
                **dict(source),
                "cover_id": f"selection-concurrency-{generation}",
                "artist": "Mastodon",
                "album": "Crack The Skye Fixture 07",
                "year": 2009,
                "width": 1800,
                "height": 1800,
                "candidate_fixture_mode": f"selection-concurrency-{generation}",
            })
            for generation, source in (
                ("a", cover_specs[0]),
                ("b", cover_specs[3] if len(cover_specs) > 3 else cover_specs[-1]),
            )
        ]
        self.cover_lookup_normal_specs = [
            prepare_provider_artwork_spec({
                **dict(cover_specs[(index - 2) % len(cover_specs)]),
                "cover_id": f"normal-crack-the-skye-{index:02d}",
                "artist": "Mastodon",
                "album": f"Crack The Skye Fixture {index:02d}",
                "year": 2009,
            })
            for index in range(2, 11)
        ]
        self.cover_specs = [
            *(dict(spec) for spec in cover_specs),
            *self.cover_lookup_normal_specs,
            *(dict(spec) for spec in self.cover_lookup_matching_specs),
            self.cover_lookup_automatic_candidate_spec,
            self.cover_lookup_watcher_candidate_spec,
            self.cover_lookup_watcher_first_acceptable_spec,
            self.cover_lookup_split_chooser_spec,
            self.cover_lookup_neutral_user_cover_spec,
            self.cover_lookup_user_improvement_spec,
            self.cover_lookup_same_art_improvement_spec,
            self.cover_lookup_alternate_improvement_spec,
            self.cover_lookup_artist_conjunction_spec,
            self.cover_lookup_split_identity_spec,
            *self.cover_lookup_selection_concurrency_specs,
        ]
        self.itunes_search_delay_lock = threading.Lock()
        self.itunes_search_delay_seconds = 0.0
        self.set_itunes_search_delay(itunes_search_delay_seconds)
        self.cover_paths = {
            str(spec["cover_id"]): Path(str(spec["staged_path"]))
            for spec in self.cover_specs
        }
        self.other_art_paths = {
            str(spec["cover_id"]): Path(str(spec["other_art_staged_path"]))
            for spec in self.cover_specs
        }
        self.apple_artwork_payloads: dict[str, bytes] = {}
        self.apple_artwork_payloads_lock = threading.Lock()
        self.lastfm_requests: list[dict[str, Any]] = []
        self.lastfm_requests_lock = threading.Lock()
        self.lastfm_state_lock = threading.Lock()
        self.lastfm_playcount = LASTFM_FAKE_TOTAL_SCROBBLES
        self.lastfm_scrobble_mode = "accept"
        self.cover_lookup_later_provider_gate = threading.Event()
        self.cover_lookup_later_provider_gate.set()
        self.musicbrainz_hydration_gate = threading.Event()
        if os.environ.get("ALBUM_HAVEN_E2E_MUSICBRAINZ_HYDRATION_HOLD") == "1":
            self.musicbrainz_hydration_gate.clear()
        else:
            self.musicbrainz_hydration_gate.set()
        self.musicbrainz_hydration_started = threading.Event()
        self.cover_lookup_candidate_image_gate = threading.Event()
        self.cover_lookup_candidate_image_gate.set()
        # Owner (2026-11-15): Sandbox2 saves pasted covers slowly; a held gate replays that window for real.
        self.pasted_cover_save_gate = threading.Event()
        self.pasted_cover_save_gate.set()
        # The next held pasted save fails instead of writing, as a save that breaks on the server does.
        self.pasted_cover_save_fails = threading.Event()
        # Holds the complete Problematic Files list so a test can prove the bounded page works first.
        self.problematic_complete_list_gate = threading.Event()
        self.problematic_complete_list_gate.set()
        # Owner (round 13): holds the real Cover Look Up gallery answer, so a test can prove the lookup opens first.
        self.cover_lookup_gallery_gate = threading.Event()
        self.cover_lookup_gallery_gate.set()
        self.cover_lookup_cancel_gate = threading.Event()
        self.cover_lookup_cancel_gate.set()
        # Library-wide Loose Tracks answers still to come back as the store's "preparing" answer, so a test can
        # prove a page recovers once the real projection is ready.
        self.deferred_library_loose_tracks_answers = 0
        self.deferred_library_loose_tracks_lock = threading.Lock()
        self.cover_lookup_mode = COVER_LOOKUP_START_MODE
        self.cover_lookup_mode_lock = threading.Lock()
        self.cover_cache_database_url = cover_cache_database_url
        # The functional seed's misses, written back through the seed's own writer whenever the mode
        # returns to the start mode, and the rows the fixture started with, which they must equal (P9-CI-033).
        self.cover_cache_seeded = dict(cover_cache_seeded or {})
        self.cover_cache_start_rows = self._read_seeded_cover_cache_rows()
        self.cover_lookup_evidence_lock = threading.Lock()
        self.cover_lookup_evidence = {
            "apple_search_requests": 0,
            "apple_artwork_requests": 0,
            "apple_search_terms": [],
            "manual_page_requests": 0,
            "manual_image_requests": 0,
            "later_provider_started": 0,
            "later_provider_completed": 0,
            "musicbrainz_started": 0,
            "musicbrainz_queries": [],
            "musicbrainz_completed": 0,
            "cover_art_archive_requests": 0,
            "cover_art_archive_release_ids": [],
            "discogs_search_requests": 0,
            "discogs_detail_requests": 0,
            "candidate_image_requests": 0,
        }
        self.discogs_release_specs = {
            str(900_000 + index): spec
            for index, spec in enumerate(self.cover_specs, start=1)
        }
        super().__init__(("127.0.0.1", port), _ProviderFixtureHandler)

    def apple_artwork_payload(self, cover_id: str) -> bytes | None:
        with self.apple_artwork_payloads_lock:
            cached_payload = self.apple_artwork_payloads.get(cover_id)
        if cached_payload is not None:
            return cached_payload
        spec = next(
            (item for item in self.cover_specs if str(item["cover_id"]) == cover_id),
            None,
        )
        cover_path = self.cover_paths.get(cover_id)
        if spec is None or cover_path is None or not cover_path.is_file():
            return None
        payload = cover_path.read_bytes()
        if str(spec.get("fixture_role") or "") not in {"base", "deluxe"}:
            return payload
        try:
            from io import BytesIO
            from PIL import Image

            width = int(spec.get("width") or 0)
            height = int(spec.get("height") or 0)
            if width <= 0 or height <= 0:
                return payload
            with Image.open(BytesIO(payload)) as source_image:
                if source_image.size == (width, height):
                    with self.apple_artwork_payloads_lock:
                        self.apple_artwork_payloads[cover_id] = payload
                    return payload
                resized_image = source_image.convert("RGB").resize(
                    (width, height),
                    Image.Resampling.LANCZOS,
                )
            try:
                output = BytesIO()
                resized_image.save(output, format="JPEG", quality=92)
                payload = output.getvalue()
            finally:
                resized_image.close()
        except (OSError, ValueError):
            return payload
        with self.apple_artwork_payloads_lock:
            self.apple_artwork_payloads[cover_id] = payload
        return payload

    def record_lastfm_request(self, request: dict[str, Any]) -> None:
        with self.lastfm_requests_lock:
            self.lastfm_requests.append(dict(request))

    def snapshot_lastfm_requests(self) -> list[dict[str, Any]]:
        with self.lastfm_requests_lock:
            return [dict(request) for request in self.lastfm_requests]

    def snapshot_lastfm_state(self) -> dict[str, object]:
        with self.lastfm_state_lock:
            return {
                "playcount": self.lastfm_playcount,
                "scrobble_mode": self.lastfm_scrobble_mode,
            }

    def reset_lastfm_fixture(self) -> None:
        with self.lastfm_requests_lock:
            self.lastfm_requests = []
        with self.lastfm_state_lock:
            self.lastfm_playcount = LASTFM_FAKE_TOTAL_SCROBBLES
            self.lastfm_scrobble_mode = "accept"

    def set_lastfm_scrobble_mode(self, mode: object) -> None:
        normalized = str(mode or "").strip()
        if normalized not in {"accept", "retryable-error"}:
            raise ValueError("Unsupported Last.fm fixture scrobble mode.")
        with self.lastfm_state_lock:
            self.lastfm_scrobble_mode = normalized

    def record_accepted_lastfm_scrobble(self) -> None:
        with self.lastfm_state_lock:
            self.lastfm_playcount += 1

    def wait_for_musicbrainz_hydration(
        self,
        mbid: str,
        *,
        heartbeat: Callable[[], None] | None = None,
    ) -> None:
        if mbid != MUSICBRAINZ_HYDRATION_MBID:
            return
        self.musicbrainz_hydration_started.set()
        while not self.musicbrainz_hydration_gate.wait(
            MUSICBRAINZ_HYDRATION_HEARTBEAT_SECONDS
        ):
            if heartbeat is not None:
                heartbeat()

    def release_musicbrainz_hydration(self) -> None:
        self.musicbrainz_hydration_gate.set()

    def snapshot_musicbrainz_hydration(self) -> dict[str, bool]:
        return {
            "started": self.musicbrainz_hydration_started.is_set(),
            "released": self.musicbrainz_hydration_gate.is_set(),
        }

    def hold_cover_lookup_later_provider(self) -> None:
        self.reset_cover_lookup_evidence()
        self.cover_lookup_later_provider_gate.clear()

    def reset_cover_lookup_evidence(self) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence = {
                "apple_search_requests": 0,
                "apple_artwork_requests": 0,
                "apple_search_terms": [],
                "manual_page_requests": 0,
                "manual_image_requests": 0,
                "later_provider_started": 0,
                "later_provider_completed": 0,
                "musicbrainz_started": 0,
                "musicbrainz_queries": [],
                "musicbrainz_completed": 0,
                "cover_art_archive_requests": 0,
                "cover_art_archive_release_ids": [],
                "discogs_search_requests": 0,
                "discogs_detail_requests": 0,
                "candidate_image_requests": 0,
            }

    def release_cover_lookup_later_provider(self) -> None:
        self.cover_lookup_later_provider_gate.set()

    def hold_cover_lookup_candidate_images(self) -> None:
        # A held provider is a slow provider: images the app's remote-image cache kept from earlier views would
        # otherwise never reach the gate. The app runs in this process, so its cache starts empty for the hold.
        from music_app.services import cover_lookup_runtime

        with cover_lookup_runtime._REMOTE_IMAGE_CACHE_LOCK:
            cover_lookup_runtime._REMOTE_IMAGE_CACHE.clear()
            cover_lookup_runtime._REMOTE_IMAGE_CACHE_BYTES = 0
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["candidate_image_requests"] = 0
        self.cover_lookup_candidate_image_gate.clear()

    def release_cover_lookup_candidate_images(self) -> None:
        self.cover_lookup_candidate_image_gate.set()

    def wait_for_pasted_cover_save(self) -> bool:
        """Waits for the held save's release; says whether it was released as a failure (and consumes that)."""
        self.pasted_cover_save_gate.wait()
        if self.pasted_cover_save_fails.is_set():
            self.pasted_cover_save_fails.clear()
            return True
        return False

    def wait_for_problematic_complete_list(self) -> None:
        self.problematic_complete_list_gate.wait()

    def wait_for_cover_lookup_gallery(self) -> None:
        self.cover_lookup_gallery_gate.wait()

    def wait_for_cover_lookup_cancel(self) -> None:
        self.cover_lookup_cancel_gate.wait()

    def take_deferred_library_loose_tracks_answer(self) -> bool:
        with self.deferred_library_loose_tracks_lock:
            if self.deferred_library_loose_tracks_answers <= 0:
                return False
            self.deferred_library_loose_tracks_answers -= 1
            return True

    def set_deferred_library_loose_tracks_answers(self, count: int) -> None:
        with self.deferred_library_loose_tracks_lock:
            self.deferred_library_loose_tracks_answers = count

    def wait_for_cover_lookup_candidate_image(self) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["candidate_image_requests"] += 1
        self.cover_lookup_candidate_image_gate.wait()

    def wait_for_cover_lookup_later_provider(
        self,
        query: str,
        *,
        provider: str = "musicbrainz",
    ) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["later_provider_started"] += 1
            if provider == "musicbrainz":
                self.cover_lookup_evidence["musicbrainz_started"] += 1
                self.cover_lookup_evidence["musicbrainz_queries"].append(str(query or ""))
        self.cover_lookup_later_provider_gate.wait()

    def record_cover_lookup_later_provider_completed(self) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["later_provider_completed"] += 1

    def set_cover_lookup_mode(self, mode: str) -> None:
        normalized_mode = str(mode or "").strip()
        if normalized_mode not in {
            "normal",
            "no-results",
            "failed",
            "failed-image",
            "metallica-mismatch",
            "service-deadline",
            "artist-conjunction",
            "split-identity",
            "watcher-split-chooser",
            "automatic-coverless",
            "automatic-scan",
            "same-art-improvement",
            "alternate-improvement",
            "owned-legacy-repair",
            "selection-concurrency-a",
            "selection-concurrency-b",
        }:
            raise ValueError(f"Unsupported cover lookup fixture mode: {normalized_mode}")
        with self.cover_lookup_mode_lock:
            self.cover_lookup_mode = normalized_mode
        if self.cover_cache_database_url:
            # A new lookup mode starts without remembered provider answers, except the "nothing found" a case
            # recorded for the albums outside it (tests/e2e/helpers/rescanCoverPassScope.js), which keep its
            # rescans' cover lookup on its own albums until the case restores them.
            import psycopg

            with psycopg.connect(self.cover_cache_database_url) as connection:
                connection.execute(
                    "delete from library.cover_provider_cache_entries"
                    " where (payload->>'e2e_rescan_scope') is distinct from 'true'"
                )
                # Back in the start mode, the app holds the misses it started with, row for row, so a
                # case's reset leaves the fixture's rows as the image froze them. A seeded key a case's
                # rescan scope holds keeps that row until the case restores it.
                restored = {}
                if normalized_mode == COVER_LOOKUP_START_MODE and self.cover_cache_seeded:
                    held = {str(row[0]) for row in connection.execute(
                        "select cache_key from library.cover_provider_cache_entries where cache_key = any(%s)",
                        (sorted(self.cover_cache_seeded),),
                    ).fetchall()}
                    restored = {key: at for key, at in self.cover_cache_seeded.items() if key not in held}
                    if restored:
                        write_functional_cover_misses(connection, restored)
            if restored:
                start_rows = [row for row in self.cover_cache_start_rows if row[0] in restored]
                if (rows := self._read_seeded_cover_cache_rows(restored)) != start_rows:
                    differing = sorted({row[0] for row in set(rows) ^ set(start_rows)})
                    raise RuntimeError(f"the reset's seeded cover misses differ from the start's rows: {differing[:5]}")

    def _read_seeded_cover_cache_rows(self, keys=None) -> list[tuple]:
        """The seeded keys' rows (or ``keys``'), as the reset compares them."""
        wanted = sorted(self.cover_cache_seeded if keys is None else keys)
        if not self.cover_cache_database_url or not wanted:
            return []
        import psycopg

        with psycopg.connect(self.cover_cache_database_url) as connection:
            return [tuple(row) for row in connection.execute(
                "select cache_key, payload::text, updated_at, expires_at from library.cover_provider_cache_entries"
                " where cache_key = any(%s) order by cache_key",
                (wanted,),
            ).fetchall()]

    def get_cover_lookup_mode(self) -> str:
        with self.cover_lookup_mode_lock:
            return self.cover_lookup_mode

    def set_owned_legacy_cover_target(self, payload) -> None:
        artist = str(payload.get("artist") or "")
        albums = [str(album or "") for album in payload.get("albums") or [payload.get("album")]]
        if not re.fullmatch(r"E2E Album Source Ownership [a-z0-9]+", artist) or not (
            set(albums) <= {"Real Album", "Wallet Album One", "Wallet Album Two"}
        ):
            raise ValueError("Cover repair provider requires the generated owned album.")
        self.cover_lookup_owned_album_targets = [{"artist": artist, "album": album, "year": 2026} for album in albums]
        self.set_cover_lookup_mode("owned-legacy-repair")

    def set_itunes_search_delay(self, delay_seconds: object) -> None:
        if isinstance(delay_seconds, bool):
            raise ValueError("Apple search fixture delay must be a non-negative number.")
        try:
            normalized_delay = float(delay_seconds)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Apple search fixture delay must be a non-negative number."
            ) from exc
        if not math.isfinite(normalized_delay) or normalized_delay < 0:
            raise ValueError("Apple search fixture delay must be a non-negative number.")
        with self.itunes_search_delay_lock:
            self.itunes_search_delay_seconds = normalized_delay

    def get_itunes_search_delay(self) -> float:
        with self.itunes_search_delay_lock:
            return self.itunes_search_delay_seconds

    def record_cover_art_archive_request(self, release_id: str) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["cover_art_archive_requests"] += 1
            self.cover_lookup_evidence["cover_art_archive_release_ids"].append(
                str(release_id or "")
            )

    def record_cover_lookup_request(self, key: str, term: str | None = None) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence[key] += 1
            if term is not None and key == "apple_search_requests":
                self.cover_lookup_evidence["apple_search_terms"].append(str(term))

    def record_musicbrainz_completed(self) -> None:
        with self.cover_lookup_evidence_lock:
            self.cover_lookup_evidence["musicbrainz_completed"] += 1
            self.cover_lookup_evidence["later_provider_completed"] += 1

    def snapshot_cover_lookup_evidence(self) -> dict[str, Any]:
        with self.cover_lookup_evidence_lock:
            evidence = dict(self.cover_lookup_evidence)
        evidence["later_provider_released"] = self.cover_lookup_later_provider_gate.is_set()
        evidence["candidate_image_released"] = self.cover_lookup_candidate_image_gate.is_set()
        evidence["mode"] = self.get_cover_lookup_mode()
        evidence["itunes_search_delay_seconds"] = self.get_itunes_search_delay()
        evidence["fixture_candidate_roles"] = (
            [
                str(spec.get("fixture_role") or "")
                for spec in self.cover_lookup_matching_specs
            ]
            if evidence["mode"] == "metallica-mismatch"
            else []
        )
        evidence["fixture_candidate_artists"] = (
            [
                str(spec.get("artist") or "")
                for spec in self.cover_lookup_matching_specs
            ]
            if evidence["mode"] == "metallica-mismatch"
            else []
        )
        evidence["fixture_original_source_sha256"] = (
            str(self.cover_lookup_matching_specs[0].get("original_source_sha256") or "")
            if evidence["mode"] == "metallica-mismatch"
            and self.cover_lookup_matching_specs
            else ""
        )
        evidence["fixture_neutral_original_source_sha256"] = (
            str(
                self.cover_lookup_neutral_user_cover_spec.get(
                    "original_source_sha256"
                )
                or ""
            )
            if evidence["mode"] == "automatic-coverless"
            else ""
        )
        return evidence


def _musicbrainz_info_credit() -> list[dict[str, Any]]:
    return [{"name": MUSICBRAINZ_INFO_ARTIST, "joinphrase": "",
             "artist": {"id": MUSICBRAINZ_INFO_ARTIST_MBID, "name": MUSICBRAINZ_INFO_ARTIST}}]


def _musicbrainz_info_group() -> dict[str, Any]:
    return {"id": MUSICBRAINZ_INFO_GROUP_MBID, "title": MUSICBRAINZ_INFO_TITLE, "primary-type": "Album",
            "secondary-types": [], "first-release-date": "1998-05-04", "genres": [], "tags": [],
            "relations": [], "artist-credit": _musicbrainz_info_credit()}


def _musicbrainz_info_release() -> dict[str, Any]:
    return {
        "id": MUSICBRAINZ_INFO_RELEASE_MBID, "title": MUSICBRAINZ_INFO_TITLE, "date": "1998-05-04",
        "status": "Official", "country": "SE", "relations": [],
        "release-group": {"id": MUSICBRAINZ_INFO_GROUP_MBID, "title": MUSICBRAINZ_INFO_TITLE,
                          "first-release-date": "1998-05-04"},
        "artist-credit": _musicbrainz_info_credit(),
        "media": [{"position": 1, "format": "CD", "track-count": len(MUSICBRAINZ_INFO_TRACKS), "tracks": [
            {"position": number, "number": str(number), "title": title, "length": seconds * 1000,
             "recording": {"id": f"0e2e0001-0000-4000-8000-{331000 + number:012d}", "title": title,
                           "length": seconds * 1000}}
            for number, (title, seconds) in enumerate(MUSICBRAINZ_INFO_TRACKS, start=1)]}],
    }


def _musicbrainz_song_release(number: int) -> dict[str, Any]:
    artist, title, songs = MUSICBRAINZ_SONG_RELEASES[number]
    details = MUSICBRAINZ_SONG_RELEASE_DETAILS.get(number, {})
    credit = [{"name": artist, "joinphrase": "", "artist": {
        "id": f"0e2e0001-0000-4000-8000-{details.get('artist', number):012d}", "name": artist, "sort-name": artist}}]
    first = details.get("first_disc", len(songs))
    discs = [(before, part) for before, part in ((0, songs[:first]), (first, songs[first:])) if part]
    return {
        "id": f"0e2e0001-0000-4000-8000-{200 + number:012d}", "title": title, "date": details.get("date", "1998-05-04"),
        "disambiguation": details.get("note", ""),
        "status": "Official", "country": "XE", "relations": [], "track-count": len(songs), "artist-credit": credit,
        "release-group": {"id": f"0e2e0001-0000-4000-8000-{100 + details.get('group', number):012d}", "title": title,
                          "primary-type": "Album", "secondary-types": [],
                          "first-release-date": details.get("first", "1998-05-04"),
                          "genres": [], "tags": [], "relations": [], "artist-credit": credit},
        "media": [{"position": disc, "format": "CD", "track-count": len(part), "tracks": [
            {"id": f"0e2e0001-0000-4000-8000-{number * 1000 + before + place:012d}", "position": place,
             "number": str(place), "title": song, "length": seconds * 1000, "artist-credit": credit,
             "recording": {"id": f"0e2e0001-0000-4000-9000-{number * 1000 + before + place:012d}", "title": song,
                           "length": seconds * 1000}}
            for place, (song, seconds) in enumerate(part, start=1)]}
            for disc, (before, part) in enumerate(discs, start=1)],
    }


def _musicbrainz_song_release_of(kind: str, mbid: str) -> dict[str, Any] | None:
    """The release with that id ("release"), or of the release group with it ("release-group")."""
    for number in MUSICBRAINZ_SONG_RELEASES:
        release = _musicbrainz_song_release(number)
        if mbid == (release if kind == "release" else release["release-group"])["id"]:
            return release
    return None


def _musicbrainz_releases_of(artist_mbid: str) -> list[dict[str, Any]]:
    """The releases of MUSICBRAINZ_LISTED_RELEASES by that artist."""
    return [release for release in map(_musicbrainz_song_release, MUSICBRAINZ_LISTED_RELEASES)
            if release["artist-credit"][0]["artist"]["id"] == artist_mbid]


def _musicbrainz_releases_found(query: dict[str, list[str]]) -> list[dict[str, Any]]:
    """The song releases a request for releases asks for: an artist's, a release group's, or those titled so."""
    if releases := _musicbrainz_releases_of(query.get("artist", [""])[0]):
        return releases
    group, words = query.get("release-group", [""])[0], query.get("query", [""])[0].casefold()
    return [release for release in map(_musicbrainz_song_release, MUSICBRAINZ_SONG_RELEASES)
            if release["release-group"]["id"] == group or release["title"].casefold() in words]


_HIBP_RANGE_PREFIX = re.compile(r"[0-9A-F]{5}")


def hibp_range_fixture_body() -> bytes:
    """A padded Pwned Passwords range answer that marks no password as breached.

    Every entry is padding (count 0), so the answer matches no password whatever its suffix.
    """
    return "\r\n".join(f"{index:035X}:0" for index in range(16)).encode("ascii")


class _ProviderFixtureHandler(BaseHTTPRequestHandler):
    server: _ProviderFixtureServer

    def do_HEAD(self) -> None:
        self._serve(include_body=False)

    def do_GET(self) -> None:
        self._serve(include_body=True)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.rstrip("/") == "/cover-lookup-fixture/control":
            self._serve_cover_lookup_control()
            return
        if parsed.path.rstrip("/") == "/lastfm-fixture/control":
            self._serve_lastfm_control()
            return
        if parsed.path.rstrip("/") == "/musicbrainz-fixture/control":
            self._serve_musicbrainz_control()
            return
        if parsed.path.rstrip("/") == "/app-fixture/control":
            self._serve_app_control()
            return
        if parsed.path.rstrip("/") != "/lastfm":
            self.send_error(404)
            return
        self._serve_lastfm_request()

    def _serve(self, *, include_body: bool) -> None:
        parsed = urlparse(self.path)
        parts = [part for part in parsed.path.split("/") if part]
        query = parse_qs(parsed.query)
        if parts == ["lastfm", "requests"]:
            self._send_json(
                {"requests": self.server.snapshot_lastfm_requests()},
                include_body=include_body,
            )
            return
        if parts == ["lastfm-fixture", "state"]:
            self._send_json(
                self.server.snapshot_lastfm_state(),
                include_body=include_body,
            )
            return
        if parts == ["musicbrainz-fixture", "state"]:
            self._send_json(
                self.server.snapshot_musicbrainz_hydration(),
                include_body=include_body,
            )
            return
        if parts == ["cover-lookup-fixture", "evidence"]:
            self._send_json(
                self.server.snapshot_cover_lookup_evidence(),
                include_body=include_body,
            )
            return
        if len(parts) == 2 and parts[0] == "range" and _HIBP_RANGE_PREFIX.fullmatch(parts[1]):
            self._send_payload(
                hibp_range_fixture_body(), "text/plain", include_body=include_body
            )
            return
        if parts in (["duckduckgo-search"], ["bing-search"]):
            self._send_payload(
                b"<!doctype html><html><body></body></html>",
                "text/html; charset=utf-8",
                include_body=include_body,
            )
            return
        if parts[:2] == ["itunes", "search"]:
            self._serve_itunes_search(query, include_body=include_body)
            return
        if parts[:2] == ["itunes", "lookup"]:
            self._serve_itunes_lookup(query, include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["apple", "album"]:
            self._serve_apple_album_page(parts[2], include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["apple", "artist"]:
            self._serve_apple_artist_page(parts[2], include_body=include_body)
            return
        if len(parts) == 4 and parts[:2] == ["apple", "artwork"]:
            self._serve_apple_artwork(
                parts[2],
                provider=query.get("provider", [""])[0],
                include_body=include_body,
            )
            return
        if parts == ["musicbrainz", "artist"]:
            self._serve_musicbrainz_artist_search(query, include_body=include_body)
            return
        if parts == ["musicbrainz", "release-group"]:
            self._serve_musicbrainz_release_groups(query, include_body=include_body)
            return
        if parts == ["musicbrainz", "release"]:
            self._serve_musicbrainz_releases(query, include_body=include_body)
            return
        if parts == ["musicbrainz", "recording"]:
            self._send_json({"count": 0, "recordings": []}, include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["musicbrainz", "release"]:
            self._serve_musicbrainz_release(parts[2], include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["musicbrainz", "release-group"]:
            self._serve_musicbrainz_release_group(parts[2], include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["musicbrainz", "artist"]:
            self._serve_musicbrainz_artist(parts[2], include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["coverartarchive", "release"]:
            self._serve_cover_art_archive(parts[2], include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["coverartarchive", "image"]:
            self._serve_cover_image(parts[2], include_body=include_body)
            return
        if parts[:3] == ["discogs", "database", "search"]:
            self._serve_discogs_search(query, include_body=include_body)
            return
        if len(parts) == 3 and parts[:2] == ["discogs", "releases"]:
            self._serve_discogs_release(parts[2], include_body=include_body)
            return
        if len(parts) == 2 and parts[0] == "manual":
            self.server.record_cover_lookup_request("manual_page_requests")
            self._serve_manual_page(parts[1], include_body=include_body)
            return
        if len(parts) == 3 and parts[0] == "manual" and parts[2] in {"cover.jpg", "other-art.jpg"}:
            self.server.record_cover_lookup_request("manual_image_requests")
            self._serve_manual_image(parts[1], parts[2], include_body=include_body)
            return
        if len(parts) != 2 or parts[0] != "covers":
            self.send_error(404)
            return
        cover_id = Path(parts[1]).stem
        cover_path = self.server.cover_paths.get(cover_id)
        if cover_path is None or not cover_path.is_file():
            self.send_error(404)
            return
        payload = cover_path.read_bytes()
        self._send_payload(payload, "image/jpeg", include_body=include_body)

    def _serve_cover_lookup_control(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            self.send_error(400)
            return
        action = str(payload.get("action") or "") if isinstance(payload, dict) else ""
        if action == "hold-later-provider":
            self.server.hold_cover_lookup_later_provider()
        elif action == "release-later-provider":
            self.server.release_cover_lookup_later_provider()
        elif action == "hold-candidate-images":
            self.server.hold_cover_lookup_candidate_images()
        elif action == "release-candidate-images":
            self.server.release_cover_lookup_candidate_images()
        elif action == "hold-pasted-cover-save":
            self.server.pasted_cover_save_gate.clear()
        elif action == "release-pasted-cover-save":
            self.server.pasted_cover_save_gate.set()
        elif action == "fail-pasted-cover-save":
            self.server.pasted_cover_save_fails.set()
            self.server.pasted_cover_save_gate.set()
        elif action == "hold-problematic-complete-list":
            self.server.problematic_complete_list_gate.clear()
        elif action == "release-problematic-complete-list":
            self.server.problematic_complete_list_gate.set()
        elif action == "hold-cover-lookup-gallery":
            self.server.cover_lookup_gallery_gate.clear()
        elif action == "release-cover-lookup-gallery":
            self.server.cover_lookup_gallery_gate.set()
        elif action == "hold-cover-lookup-cancel":
            self.server.cover_lookup_cancel_gate.clear()
        elif action == "release-cover-lookup-cancel":
            self.server.cover_lookup_cancel_gate.set()
        elif action == "defer-next-library-loose-tracks":
            self.server.set_deferred_library_loose_tracks_answers(1)
        elif action == "reset-library-loose-tracks-deferral":
            self.server.set_deferred_library_loose_tracks_answers(0)
        elif action == "reset-evidence":
            self.server.reset_cover_lookup_evidence()
        elif action == "set-itunes-search-delay":
            try:
                self.server.set_itunes_search_delay(payload.get("delay_seconds"))
            except ValueError:
                self.send_error(400)
                return
        elif action == "set-mode":
            try:
                self.server.set_cover_lookup_mode(str(payload.get("mode") or ""))
            except ValueError:
                self.send_error(400)
                return
        elif action == "set-owned-legacy-repair":
            try:
                self.server.set_owned_legacy_cover_target(payload)
            except ValueError:
                self.send_error(400)
                return
        else:
            self.send_error(400)
            return
        self._send_json(
            self.server.snapshot_cover_lookup_evidence(),
            include_body=True,
        )

    def _serve_lastfm_control(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            self.send_error(400)
            return
        action = str(payload.get("action") or "") if isinstance(payload, dict) else ""
        if action == "reset":
            self.server.reset_lastfm_fixture()
        elif action == "set-scrobble-mode":
            try:
                self.server.set_lastfm_scrobble_mode(payload.get("mode"))
            except ValueError:
                self.send_error(400)
                return
        else:
            self.send_error(400)
            return
        self._send_json(self.server.snapshot_lastfm_state(), include_body=True)

    def _serve_musicbrainz_control(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            self.send_error(400)
            return
        if not isinstance(payload, dict) or payload.get("action") != "release-hydration":
            self.send_error(400)
            return
        self.server.release_musicbrainz_hydration()
        self._send_json(self.server.snapshot_musicbrainz_hydration(), include_body=True)

    def _serve_app_control(self) -> None:
        """The runner's clean stop (run-playwright.cjs stopManagedIsolatedApp): SIGTERM to this process, which
        uvicorn answers with a graceful shutdown (and install_shutdown_handlers before it serves), so main's
        cleanup runs instead of being cut off by a forced kill."""
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(content_length).decode("utf-8"))
        except (ValueError, json.JSONDecodeError):
            self.send_error(400)
            return
        action = payload.get("action") if isinstance(payload, dict) else None
        if action == "reset-playback-handover":
            self._serve_playback_handover_reset(payload)
            return
        if action != "shutdown":
            self.send_error(400)
            return
        global _shutdown_requested_at
        _shutdown_requested_at = time.perf_counter()
        self._send_json({"shutdown": "requested"}, include_body=True)
        signal.raise_signal(signal.SIGTERM)

    def _serve_playback_handover_reset(self, payload: dict[str, Any]) -> None:
        """Between two cases (worker_account_reset.py, before it restores app.playback_claims): forgets what
        the handover hub remembers of the account. 409 while the account still has a socket or a press."""
        from tests.e2e.support.playback_handover_reset import HandoverBusy

        reset = getattr(self.server, "playback_handover_reset", None)
        account_id = payload.get("account_id")
        if reset is None or not isinstance(account_id, int) or isinstance(account_id, bool):
            self.send_error(400)
            return
        try:
            result = reset.reset(account_id)
        except HandoverBusy as error:
            self._send_json({"error": str(error)}, include_body=True, status=409)
            return
        self._send_json(result, include_body=True)

    def _serve_lastfm_request(self) -> None:
        try:
            content_length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self.send_error(400)
            return
        body = self.rfile.read(content_length)
        decoded = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        params = {key: values[-1] for key, values in decoded.items() if values}
        supplied_signature = str(params.get("api_sig") or "")
        signature_params = {
            key: value
            for key, value in params.items()
            if key not in {"api_sig", "format"}
        }
        signature_base = "".join(
            f"{key}{value}" for key, value in sorted(signature_params.items())
        ) + LASTFM_FAKE_API_SECRET
        expected_signature = hashlib.md5(signature_base.encode("utf-8")).hexdigest()
        signature_valid = supplied_signature == expected_signature
        method = str(params.get("method") or "")
        # A batched track.scrobble names each listen's fields with an index: track[0], track[1], ...
        batch_size = sum(1 for key in params if key.startswith("track["))
        suffixes = [f"[{index}]" for index in range(batch_size)] or [""]
        for suffix in suffixes:
            self.server.record_lastfm_request({
                "method": method,
                "signature_valid": signature_valid,
                "api_key_valid": params.get("api_key") == LASTFM_FAKE_API_KEY,
                "artist": str(params.get(f"artist{suffix}") or ""),
                "track": str(params.get(f"track{suffix}") or ""),
                "album": str(params.get(f"album{suffix}") or ""),
                "album_artist": str(params.get(f"albumArtist{suffix}") or ""),
                "duration": str(params.get(f"duration{suffix}") or ""),
                "track_number": str(params.get(f"trackNumber{suffix}") or ""),
                "timestamp": str(params.get(f"timestamp{suffix}") or ""),
                "chosen_by_user": str(params.get(f"chosenByUser{suffix}") or ""),
                "session_key_valid": params.get("sk") == LASTFM_FAKE_SESSION_KEY,
                "fixture_scrobble_mode": self.server.snapshot_lastfm_state()[
                    "scrobble_mode"
                ],
            })

        if not signature_valid or params.get("api_key") != LASTFM_FAKE_API_KEY:
            self._send_lastfm_xml(
                '<lfm status="failed"><error code="13">Invalid method signature supplied</error></lfm>',
                status=403,
            )
            return
        if method == "auth.getMobileSession":
            if (
                params.get("username") != LASTFM_FAKE_USERNAME
                or params.get("password") != LASTFM_FAKE_PASSWORD
            ):
                self._send_lastfm_xml(
                    '<lfm status="failed"><error code="4">Invalid username or password</error></lfm>',
                    status=403,
                )
                return
            self._send_lastfm_xml(
                '<lfm status="ok"><session>'
                f'<name>{LASTFM_FAKE_USERNAME}</name>'
                f'<key>{LASTFM_FAKE_SESSION_KEY}</key>'
                '<subscriber>0</subscriber>'
                '</session></lfm>'
            )
            return
        if method == "user.getInfo":
            if params.get("user") != LASTFM_FAKE_USERNAME:
                self._send_lastfm_xml(
                    '<lfm status="failed"><error code="6">User not found</error></lfm>',
                    status=404,
                )
                return
            playcount = self.server.snapshot_lastfm_state()["playcount"]
            self._send_lastfm_xml(
                '<lfm status="ok"><user>'
                f'<name>{LASTFM_FAKE_USERNAME}</name>'
                f'<playcount>{playcount}</playcount>'
                '</user></lfm>'
            )
            return
        if params.get("sk") != LASTFM_FAKE_SESSION_KEY:
            self._send_lastfm_xml(
                '<lfm status="failed"><error code="9">Invalid session key</error></lfm>',
                status=403,
            )
            return
        if method == "track.updateNowPlaying":
            self._send_lastfm_xml('<lfm status="ok"><nowplaying /></lfm>')
            return
        if method == "track.scrobble":
            if self.server.snapshot_lastfm_state()["scrobble_mode"] == "retryable-error":
                self._send_lastfm_xml(
                    '<lfm status="failed"><error code="11">Service Offline</error></lfm>',
                    status=503,
                )
                return
            for _suffix in suffixes:
                self.server.record_accepted_lastfm_scrobble()
            self._send_lastfm_xml(
                f'<lfm status="ok"><scrobbles accepted="{len(suffixes)}" ignored="0">'
                + '<scrobble><ignoredmessage code="0"></ignoredmessage></scrobble>' * len(suffixes)
                + '</scrobbles></lfm>'
            )
            return
        self._send_lastfm_xml(
            '<lfm status="failed"><error code="3">Invalid Method</error></lfm>',
            status=400,
        )

    def _send_lastfm_xml(self, payload: str, *, status: int = 200) -> None:
        encoded = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(encoded)

    def _matching_specs(self, query_text: object) -> list[dict[str, Any]]:
        normalized_query = _normalize_provider_query(query_text)
        mode = self.server.get_cover_lookup_mode()
        if mode == "owned-legacy-repair":
            return [
                {**dict(self.server.cover_lookup_user_improvement_spec), **target}
                for target in self.server.cover_lookup_owned_album_targets
                if _normalize_provider_query(f"{target['artist']} {target['album']}") in normalized_query
            ]
        if mode == "no-results":
            return []
        if mode == "metallica-mismatch":
            return [dict(spec) for spec in self.server.cover_lookup_matching_specs]
        if mode == "artist-conjunction":
            return [dict(self.server.cover_lookup_artist_conjunction_spec)]
        if mode == "split-identity":
            return [dict(self.server.cover_lookup_split_identity_spec)]
        if mode == "watcher-split-chooser":
            return [dict(self.server.cover_lookup_split_chooser_spec)]
        if mode in {"selection-concurrency-a", "selection-concurrency-b"}:
            index = 0 if mode.endswith("-a") else 1
            if _normalize_provider_query("E2E Rarity Artist Queued Album Rename Fixture") in normalized_query:
                return [{
                    **dict(self.server.cover_lookup_selection_concurrency_specs[index]),
                    "artist": "E2E Rarity Artist",
                    "album": "Queued Album Rename Fixture",
                    "year": 2026,
                }]
            if _normalize_provider_query("Mastodon Crack The Skye Fixture 07") in normalized_query:
                return [dict(self.server.cover_lookup_selection_concurrency_specs[index])]
            return []
        if mode == "automatic-coverless":
            if _normalize_provider_query("Mastodon Crack The Skye Fixture 08") in normalized_query:
                return [dict(self.server.cover_lookup_automatic_candidate_spec)]
            if _normalize_provider_query("Mastodon Crack The Skye Fixture 09") in normalized_query:
                return [dict(self.server.cover_lookup_neutral_user_cover_spec)]
            if _normalize_provider_query(
                "Watcher Automatic Cover Album"
            ) in normalized_query:
                return [dict(self.server.cover_lookup_watcher_candidate_spec)]
            if _normalize_provider_query(
                "Watcher First Acceptable Album"
            ) in normalized_query:
                return [dict(self.server.cover_lookup_watcher_first_acceptable_spec)]
            return []
        if _normalize_provider_query("Mastodon Crack The Skye Fixture 08") in normalized_query:
            return [dict(self.server.cover_lookup_automatic_candidate_spec)]
        if _normalize_provider_query("Mastodon Crack The Skye Fixture 09") in normalized_query:
            if mode == "same-art-improvement":
                return [dict(self.server.cover_lookup_same_art_improvement_spec)]
            if mode == "alternate-improvement":
                return [dict(self.server.cover_lookup_alternate_improvement_spec)]
            return [dict(self.server.cover_lookup_user_improvement_spec)]
        if mode in {
            "automatic-scan",
            "same-art-improvement",
            "alternate-improvement",
        }:
            return []
        matches = [
            spec
            for spec in self.server.cover_specs
            if not str(spec.get("candidate_fixture_mode") or "")
            if _normalize_provider_query(spec.get("artist")) in normalized_query
            and _normalize_provider_query(spec.get("album")) in normalized_query
        ]
        return matches or self.server.cover_specs[:1]

    def _base_url(self) -> str:
        _host, port = self.server.server_address[:2]
        return f"http://{_PUBLIC_COVER_FIXTURE_HOST}:{port}"

    def _itunes_album(self, spec: dict[str, Any]) -> dict[str, Any]:
        cover_id = str(spec["cover_id"])
        year = int(spec.get("year") or 2000)
        return {
            "wrapperType": "collection",
            "collectionType": "Album",
            "artistId": abs(hash(str(spec.get("artist") or "fixture"))) % 1_000_000 + 1,
            "collectionId": abs(hash(cover_id)) % 1_000_000 + 1,
            "artistName": str(spec.get("artist") or "Fixture Artist"),
            "collectionName": str(spec.get("album") or "Fixture Album"),
            "collectionViewUrl": f"{self._base_url()}/apple/album/{cover_id}",
            "artistViewUrl": f"{self._base_url()}/apple/artist/{cover_id}",
            "artworkUrl100": f"{self._base_url()}/apple/artwork/{cover_id}/100x100bb.jpg",
            "releaseDate": f"{year}-01-01T00:00:00Z",
        }

    def _serve_itunes_search(self, query: dict[str, list[str]], *, include_body: bool) -> None:
        term = query.get("term", [""])[0]
        self.server.record_cover_lookup_request("apple_search_requests", term)
        if self.server.get_cover_lookup_mode() == "failed":
            self._send_json([], include_body=include_body)
            return
        specs = self._matching_specs(term)
        itunes_search_delay_seconds = self.server.get_itunes_search_delay()
        if itunes_search_delay_seconds > 0 and (
            specs or self.server.get_cover_lookup_mode() == "normal"
        ):
            time.sleep(itunes_search_delay_seconds)
        if query.get("entity", [""])[0] == "musicArtist":
            results = [
                {
                    "wrapperType": "artist",
                    "artistType": "Artist",
                    "artistId": self._itunes_album(spec)["artistId"],
                    "artistName": str(spec.get("artist") or "Fixture Artist"),
                    "artistLinkUrl": f"{self._base_url()}/apple/artist/{spec['cover_id']}",
                    "artistViewUrl": f"{self._base_url()}/apple/artist/{spec['cover_id']}",
                }
                for spec in specs
            ]
        else:
            results = [self._itunes_album(spec) for spec in specs]
        self._send_json({"resultCount": len(results), "results": results}, include_body=include_body)

    def _serve_itunes_lookup(self, query: dict[str, list[str]], *, include_body: bool) -> None:
        artist_id = query.get("id", [""])[0]
        results = [
            self._itunes_album(spec)
            for spec in self.server.cover_specs
            if str(self._itunes_album(spec)["artistId"]) == artist_id
        ]
        self._send_json({"resultCount": len(results), "results": results}, include_body=include_body)

    def _spec_by_cover_id(self, cover_id: str) -> dict[str, Any] | None:
        return next(
            (spec for spec in self.server.cover_specs if str(spec["cover_id"]) == cover_id),
            None,
        )

    def _serve_apple_album_page(self, cover_id: str, *, include_body: bool) -> None:
        spec = self._spec_by_cover_id(cover_id)
        if spec is None:
            self.send_error(404)
            return
        artist = escape(str(spec.get("artist") or "Fixture Artist"), quote=True)
        album = escape(str(spec.get("album") or "Fixture Album"), quote=True)
        year = int(spec.get("year") or 2000)
        artwork_url = f"{self._base_url()}/apple/artwork/{cover_id}/100x100bb.jpg"
        payload = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{album} by {artist} on Apple Music</title>
  <meta property="og:title" content="{album}">
  <meta property="og:description" content="{album} by {artist} on Apple Music. Released {year}.">
  <meta property="og:image" content="{artwork_url}">
</head>
<body>
  <main><article aria-label="{album} by {artist}">
    <picture slot="artwork"><img alt="{album} by {artist}" src="{artwork_url}"></picture>
  </article></main>
</body>
</html>""".encode("utf-8")
        self._send_payload(payload, "text/html; charset=utf-8", include_body=include_body)

    def _serve_apple_artist_page(self, cover_id: str, *, include_body: bool) -> None:
        spec = self._spec_by_cover_id(cover_id)
        if spec is None:
            self.send_error(404)
            return
        artist = escape(str(spec.get("artist") or "Fixture Artist"), quote=True)
        album = escape(str(spec.get("album") or "Fixture Album"), quote=True)
        album_url = f"{self._base_url()}/apple/album/{cover_id}"
        payload = f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><title>{artist} on Apple Music</title></head>
<body><main><section aria-label="Albums">
  <a href="{album_url}" aria-label="{album} by {artist}">{album}</a>
</section></main></body>
</html>""".encode("utf-8")
        self._send_payload(payload, "text/html; charset=utf-8", include_body=include_body)

    def _serve_apple_artwork(
        self,
        cover_id: str,
        *,
        provider: str,
        include_body: bool,
    ) -> None:
        if self.server.get_cover_lookup_mode() == "failed-image":
            self.send_error(404)
            return
        if (
            cover_id == "provider-storage-policy-cover" and provider == "apple"
        ) or cover_id == "selection-concurrency-b":
            self.server.wait_for_cover_lookup_candidate_image()
        self.server.record_cover_lookup_request("apple_artwork_requests")
        payload = self.server.apple_artwork_payload(cover_id)
        if payload is None:
            self.send_error(404)
            return
        self._send_payload(payload, "image/jpeg", include_body=include_body)

    def _serve_musicbrainz_releases(self, query: dict[str, list[str]], *, include_body: bool) -> None:
        if query.get("release-group", [""])[0] == MUSICBRAINZ_INFO_GROUP_MBID:
            self._send_json({"release-count": 1, "releases": [_musicbrainz_info_release()]}, include_body=include_body)
            return
        if query.get("release-group", [""])[0] == MUSICBRAINZ_OUTAGE_GROUP_MBID:
            self._send_json(
                {"release-count": 1, "releases": [self._musicbrainz_outage_release()]},
                include_body=include_body,
            )
            return
        if releases := _musicbrainz_releases_found(query):
            self._send_json({"count": len(releases), "release-count": len(releases), "releases": releases},
                            include_body=include_body)
            return
        query_text = query.get("query", [""])[0]
        if MUSICBRAINZ_OUTAGE_ALBUM.casefold() in query_text.casefold():
            self._send_json(
                {"count": 1, "releases": [self._musicbrainz_outage_release()]},
                include_body=include_body,
            )
            return
        self.server.wait_for_cover_lookup_later_provider(query_text)
        specs = self._matching_specs(query_text)
        releases = [
            {
                "id": str(spec["cover_id"]),
                "title": str(spec.get("album") or "Fixture Album"),
                "date": f"{int(spec.get('year') or 2000)}-01-01",
                "artist-credit": [{"name": str(spec.get("artist") or "Fixture Artist")}],
            }
            for spec in specs
        ]
        self._send_json({"count": len(releases), "releases": releases}, include_body=include_body)
        self.server.record_musicbrainz_completed()

    def _serve_musicbrainz_artist_search(
        self,
        query: dict[str, list[str]],
        *,
        include_body: bool,
    ) -> None:
        query_text = query.get("query", [""])[0]
        artists = []
        if MUSICBRAINZ_OUTAGE_ARTIST.casefold() in query_text.casefold():
            artists.append({
                "id": MUSICBRAINZ_OUTAGE_MBID,
                "name": MUSICBRAINZ_OUTAGE_ARTIST,
                "score": 100,
                "type": "Group",
                "country": "US",
            })
        # By the name's words in any order, as MusicBrainz finds an artist.
        listed = {release["artist-credit"][0]["artist"]["id"]: release["artist-credit"][0]["name"]
                  for release in map(_musicbrainz_song_release, MUSICBRAINZ_LISTED_RELEASES)}
        artists += [
            {"id": mbid, "name": name, "score": 100, "type": "Group"} for mbid, name in listed.items()
            if all(word in query_text.casefold() for word in name.casefold().split())
        ]
        self._send_json({"count": len(artists), "artists": artists}, include_body=include_body)

    def _serve_musicbrainz_release_groups(
        self,
        query: dict[str, list[str]],
        *,
        include_body: bool,
    ) -> None:
        groups = []
        if query.get("artist", [""])[0] == MUSICBRAINZ_OUTAGE_MBID:
            groups.append({
                "id": MUSICBRAINZ_OUTAGE_GROUP_MBID,
                "title": MUSICBRAINZ_OUTAGE_ALBUM,
                "first-release-date": "2019",
            })
        groups += {release["release-group"]["id"]: release["release-group"]
                   for release in _musicbrainz_releases_of(query.get("artist", [""])[0])}.values()
        self._send_json(
            {"release-group-count": len(groups), "release-groups": groups},
            include_body=include_body,
        )

    def _musicbrainz_outage_release(self) -> dict[str, Any]:
        return {
            "id": MUSICBRAINZ_OUTAGE_RELEASE_MBID,
            "title": MUSICBRAINZ_OUTAGE_ALBUM,
            "date": "2019-01-01",
            "track-count": 18,
            "release-group": {
                "id": MUSICBRAINZ_OUTAGE_GROUP_MBID,
                "title": MUSICBRAINZ_OUTAGE_ALBUM,
            },
            "artist-credit": [{
                "name": MUSICBRAINZ_OUTAGE_ARTIST,
                "artist": {"id": MUSICBRAINZ_OUTAGE_MBID, "name": MUSICBRAINZ_OUTAGE_ARTIST},
            }],
            "media": [{
                "position": 1,
                "track-count": 18,
                "tracks": [
                    {"title": f"The Pure Shine Track {index}", "length": 180000}
                    for index in range(1, 19)
                ],
            }],
        }

    def _serve_musicbrainz_release_group(self, mbid: str, *, include_body: bool) -> None:
        if found := _musicbrainz_song_release_of("release-group", mbid):
            self._send_json(found["release-group"], include_body=include_body)
            return
        if mbid != MUSICBRAINZ_INFO_GROUP_MBID:
            self.send_error(404)
            return
        self._send_json(_musicbrainz_info_group(), include_body=include_body)

    def _serve_musicbrainz_release(self, mbid: str, *, include_body: bool) -> None:
        if mbid == MUSICBRAINZ_INFO_RELEASE_MBID:
            self._send_json(_musicbrainz_info_release(), include_body=include_body)
            return
        if found := _musicbrainz_song_release_of("release", mbid):
            self._send_json(found, include_body=include_body)
            return
        if mbid != MUSICBRAINZ_OUTAGE_RELEASE_MBID:
            self.send_error(404)
            return
        self._send_json(self._musicbrainz_outage_release(), include_body=include_body)

    def _serve_musicbrainz_artist(self, mbid: str, *, include_body: bool) -> None:
        fixture = MUSICBRAINZ_ARTIST_FIXTURES.get(mbid)
        if fixture is None:
            self.send_error(404)
            return
        name, country = fixture
        genres = (
            [
                {"name": "progressive rock", "count": 12},
                {"name": "art rock", "count": 8},
                {"name": "doom metal", "count": 4},
                {"name": "folk rock", "count": 2},
            ]
            if mbid == MUSICBRAINZ_HYDRATION_MBID
            else [{"name": "rock", "count": 4}]
            if mbid == MUSICBRAINZ_OUTAGE_MBID
            else []
        )
        payload = {
            "id": mbid,
            "name": name,
            "sort-name": name,
            "type": "Group",
            "country": country,
            "aliases": [],
            "genres": genres,
            "tags": [],
        }
        if mbid == MUSICBRAINZ_HYDRATION_MBID and include_body:
            self._send_held_musicbrainz_json(mbid, payload)
            return
        self._send_json(payload, include_body=include_body)

    def _send_held_musicbrainz_json(self, mbid: str, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()

        def heartbeat() -> None:
            self.wfile.write(b" ")
            self.wfile.flush()

        self.server.wait_for_musicbrainz_hydration(mbid, heartbeat=heartbeat)
        self.wfile.write(body)
        self.wfile.flush()
        self.close_connection = True

    def _serve_cover_art_archive(self, release_id: str, *, include_body: bool) -> None:
        # Read the failure mode only after a held search is released.
        self.server.cover_lookup_later_provider_gate.wait()
        self.server.record_cover_art_archive_request(release_id)
        spec = next(
            (item for item in self.server.cover_specs if str(item["cover_id"]) == release_id),
            None,
        )
        if spec is None:
            self.send_error(404)
            return
        image_url = f"{self._base_url()}/coverartarchive/image/{release_id}.jpg"
        other_art_url = (
            f"{self._base_url()}/manual/{release_id}/other-art.jpg"
            "?source=cover_art_archive"
        )
        self._send_json(
            {
                "release": release_id,
                "images": [
                    {
                        "front": True,
                        "back": False,
                        "types": ["Front"],
                        "image": image_url,
                        "thumbnails": {"large": image_url, "small": image_url},
                        "width": (
                            "invalid-width"
                            if self.server.get_cover_lookup_mode() == "failed"
                            else int(spec.get("width") or 1000)
                        ),
                        "height": int(spec.get("height") or 1000),
                    },
                    {
                        "front": False,
                        "back": False,
                        "types": ["Booklet"],
                        "image": other_art_url,
                        "thumbnails": {"large": other_art_url, "small": other_art_url},
                        "width": int(spec.get("other_art_width") or 1000),
                        "height": int(spec.get("other_art_height") or 1500),
                    },
                ],
            },
            include_body=include_body,
        )

    def _serve_cover_image(self, filename: str, *, include_body: bool) -> None:
        cover_id = Path(filename).stem
        if cover_id == "selection-concurrency-b":
            self.server.wait_for_cover_lookup_candidate_image()
        cover_path = self.server.cover_paths.get(cover_id)
        if cover_path is None or not cover_path.is_file():
            self.send_error(404)
            return
        self._send_payload(cover_path.read_bytes(), "image/jpeg", include_body=include_body)

    def _serve_discogs_search(
        self,
        query: dict[str, list[str]],
        *,
        include_body: bool,
    ) -> None:
        query_text = " ".join(
            str(value)
            for key in ("artist", "release_title", "q", "year")
            for value in query.get(key, [])
        )
        self.server.record_cover_lookup_request("discogs_search_requests")
        if self.server.get_cover_lookup_mode() == "failed":
            self._send_json({"results": []}, include_body=include_body)
            return
        self.server.wait_for_cover_lookup_later_provider(
            query_text,
            provider="discogs",
        )
        matching_specs = self._matching_specs(query_text)
        release_id_by_cover_id = {
            str(spec.get("cover_id") or ""): release_id
            for release_id, spec in self.server.discogs_release_specs.items()
        }
        results = []
        for spec in matching_specs[:4]:
            release_id = release_id_by_cover_id.get(str(spec.get("cover_id") or ""))
            if not release_id:
                continue
            artist = str(spec.get("artist") or "Fixture Artist")
            album = str(spec.get("album") or "Fixture Album")
            image_url = f"{self._base_url()}/covers/{spec['cover_id']}.jpg"
            results.append({
                "id": int(release_id),
                "type": "release",
                "title": f"{artist} - {album}",
                "artist": artist,
                "year": int(spec.get("year") or 2000),
                "resource_url": f"https://api.discogs.com/releases/{release_id}",
                "uri": f"https://www.discogs.com/release/{release_id}",
                "cover_image": image_url,
                "thumb": image_url,
                "format": ["Album"],
                "country": "US",
            })
        self.server.record_cover_lookup_later_provider_completed()
        self._send_json({"pagination": {"items": len(results)}, "results": results}, include_body=include_body)

    def _serve_discogs_release(self, release_id: str, *, include_body: bool) -> None:
        self.server.record_cover_lookup_request("discogs_detail_requests")
        spec = self.server.discogs_release_specs.get(str(release_id or ""))
        if spec is None:
            self.send_error(404)
            return
        artist = str(spec.get("artist") or "Fixture Artist")
        album = str(spec.get("album") or "Fixture Album")
        image_url = f"{self._base_url()}/covers/{spec['cover_id']}.jpg"
        other_art_url = (
            f"{self._base_url()}/manual/{spec['cover_id']}/other-art.jpg?source=discogs"
        )
        self._send_json(
            {
                "id": int(release_id),
                "title": album,
                "artists_sort": artist,
                "year": int(spec.get("year") or 2000),
                "uri": f"https://www.discogs.com/release/{release_id}",
                "images": [
                    {
                        "type": "primary",
                        "uri": image_url,
                        "uri150": image_url,
                        "width": int(spec.get("width") or 1000),
                        "height": int(spec.get("height") or 1000),
                    },
                    {
                        "type": "secondary",
                        "uri": other_art_url,
                        "uri150": other_art_url,
                        "width": int(spec.get("other_art_width") or 1000),
                        "height": int(spec.get("other_art_height") or 1500),
                    },
                ],
            },
            include_body=include_body,
        )

    def _serve_manual_page(self, cover_id: str, *, include_body: bool) -> None:
        spec = self._spec_by_cover_id(cover_id)
        if spec is None:
            self.send_error(404)
            return
        if self.server.get_cover_lookup_mode() == "service-deadline":
            time.sleep(25.0)
        artist = escape(str(spec.get("artist") or "Fixture Artist"), quote=True)
        album = escape(str(spec.get("album") or "Fixture Album"), quote=True)
        year = int(spec.get("year") or 2000)
        cover_url = f"{self._base_url()}/manual/{cover_id}/cover.jpg"
        payload = f"""<!doctype html>
<html lang="en"><head>
  <meta charset="utf-8">
  <title>{album} by {artist}</title>
  <meta property="og:title" content="{album}">
  <meta property="og:description" content="{album} by {artist}. Released {year}.">
  <meta property="og:image" content="{cover_url}">
</head><body>
  <img src="/manual/{cover_id}/cover.jpg" alt="{album} by {artist}">
  <button type="button" disabled>Copy image</button>
  <p role="status">Preparing image</p>
  <script>
    const image = document.querySelector('img');
    const button = document.querySelector('button');
    const status = document.querySelector('[role="status"]');
    let png;
    // Draw the loaded source at the clipboard canvas size. An eager full-size
    // decode can fail independently of the browser's normal canvas draw path.
    new Promise((resolve, reject) => {{
      const loaded = () => {{
        if (image.naturalWidth > 0 && image.naturalHeight > 0) resolve();
        else reject(new Error('Image load failed'));
      }};
      if (image.complete) loaded();
      else {{
        image.addEventListener('load', loaded, {{ once: true }});
        image.addEventListener('error', () => reject(new Error('Image load failed')), {{ once: true }});
      }}
    }}).then(() => {{
      const canvas = document.createElement('canvas');
      const scale = Math.min(1, 512 / Math.max(image.naturalWidth, image.naturalHeight));
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
      return new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    }}).then(blob => {{
      if (!blob) throw new Error('Image conversion failed');
      png = blob;
      button.disabled = false;
      status.textContent = 'Image ready';
    }}).catch(() => {{ status.textContent = 'Image preparation failed'; }});
    button.addEventListener('click', async () => {{
      try {{
        await navigator.clipboard.write([new ClipboardItem({{ 'image/png': png }})]);
        status.textContent = 'Image copied';
      }} catch {{
        status.textContent = 'Image copy failed';
      }}
    }});
  </script>
</body></html>""".encode("utf-8")
        self._send_payload(payload, "text/html; charset=utf-8", include_body=include_body)

    def _serve_manual_image(self, cover_id: str, image_name: str, *, include_body: bool) -> None:
        image_paths = (
            self.server.other_art_paths
            if image_name == "other-art.jpg"
            else self.server.cover_paths
        )
        image_path = image_paths.get(cover_id)
        if image_path is None or not image_path.is_file():
            self.send_error(404)
            return
        self._send_payload(image_path.read_bytes(), "image/jpeg", include_body=include_body)

    def _send_json(self, payload: dict[str, Any], *, include_body: bool, status: int = 200) -> None:
        self._send_payload(
            json.dumps(payload, ensure_ascii=True).encode("utf-8"),
            "application/json",
            include_body=include_body,
            status=status,
        )

    def _send_payload(self, payload: bytes, content_type: str, *, include_body: bool, status: int = 200) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if include_body:
            self.wfile.write(payload)

    def log_message(self, _format: str, *_args: object) -> None:
        return


class ProviderFixtureService:
    def __init__(
        self,
        port: int,
        cover_specs: list[dict[str, Any]],
        *,
        cover_cache_database_url: str | None = None,
        cover_cache_seeded: dict[str, float] | None = None,
        derivative_root: Path | None = None,
        itunes_search_delay_seconds: float = 0,
    ) -> None:
        self._server = _ProviderFixtureServer(
            port,
            cover_specs,
            cover_cache_database_url=cover_cache_database_url,
            cover_cache_seeded=cover_cache_seeded,
            derivative_root=derivative_root,
            itunes_search_delay_seconds=itunes_search_delay_seconds,
        )
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            # A short poll, so stop() does not wait up to the default half second for the loop to notice.
            kwargs={"poll_interval": PROVIDER_FIXTURE_POLL_SECONDS},
            name="album-haven-e2e-provider-fixture",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def attach_playback_handover_reset(self, reset: Any) -> None:
        self._server.playback_handover_reset = reset

    def gate_pasted_cover_saves(self) -> None:
        # The real save still runs and writes the file; it only starts once the test releases the gate. Released
        # with fail-pasted-cover-save, its cover.jpg write fails inside the save's own transaction, so the save
        # rolls back and answers its own error exactly as a real write failure does.
        from music_app.routes import api_wave_d_asgi_routes
        from music_app.services import user_cover_save

        save = api_wave_d_asgi_routes._save_pasted_cover
        write = user_cover_save.begin_prepared_remote_cover_promotion
        failing = threading.local()

        def gated_save(*args, **kwargs):
            failing.write = self._server.wait_for_pasted_cover_save()
            try:
                return save(*args, **kwargs)
            finally:
                failing.write = False

        def gated_write(*args, **kwargs):
            if getattr(failing, "write", False):
                raise OSError("The pasted cover could not be written (E2E fixture).")
            return write(*args, **kwargs)

        api_wave_d_asgi_routes._save_pasted_cover = gated_save
        user_cover_save.begin_prepared_remote_cover_promotion = gated_write

    def gate_problematic_complete_list(self) -> None:
        # The real complete list is still built and returned; it only starts once the test releases it.
        from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

        build = PostgresLibraryBrowseRepository.build_problematic_files_payload

        def gated_build(repository, *args, **kwargs):
            self._server.wait_for_problematic_complete_list()
            return build(repository, *args, **kwargs)

        PostgresLibraryBrowseRepository.build_problematic_files_payload = gated_build

    def gate_cover_lookup_gallery(self) -> None:
        # The real gallery answer is still read and returned; its first read only starts once the test releases it.
        from music_app.routes import api_wave_d_asgi_routes

        read_task = api_wave_d_asgi_routes.read_cover_lookup_task

        def gated_read_task(*args, **kwargs):
            self._server.wait_for_cover_lookup_gallery()
            return read_task(*args, **kwargs)

        api_wave_d_asgi_routes.read_cover_lookup_task = gated_read_task

    def gate_cover_lookup_cancel(self) -> None:
        # The real cancel still runs and answers; it only starts once the test releases it, so a test can let the
        # search end while a Cancel the user already pressed is on its way.
        from music_app.routes import api_wave_d_asgi_routes

        cancel = api_wave_d_asgi_routes.cancel_cover_lookup_task_payload

        def gated_cancel(*args, **kwargs):
            self._server.wait_for_cover_lookup_cancel()
            return cancel(*args, **kwargs)

        api_wave_d_asgi_routes.cancel_cover_lookup_task_payload = gated_cancel

    def defer_library_loose_tracks_answers(self) -> None:
        # An armed answer is exactly the store's "preparing" answer (library_browse_postgres: not ready and no rows
        # stored yet); every other answer is the real read. Artist and availability reads are never deferred.
        from music_app.services.library_browse_postgres import (
            NON_ALBUM_EXCEPTION_VALUES,
            PostgresLibraryBrowseRepository,
        )

        build = PostgresLibraryBrowseRepository.build_library_loose_tracks_payload

        def deferrable_build(repository, *args, query_params=None, **kwargs):
            params = query_params or {}
            library_wide = not str(params.get("artist") or "").strip() and not str(params.get("availability") or "").strip()
            if library_wide and self._server.take_deferred_library_loose_tracks_answer():
                return {
                    "library_non_album_tracks": [],
                    "non_album_tracks_deferred": True,
                    "non_album_exception_values": sorted(set(NON_ALBUM_EXCEPTION_VALUES.values())),
                }
            return build(repository, *args, query_params=query_params, **kwargs)

        PostgresLibraryBrowseRepository.build_library_loose_tracks_payload = deferrable_build

    def stop(self) -> None:
        self._server.set_deferred_library_loose_tracks_answers(0)
        self._server.release_cover_lookup_later_provider()
        self._server.release_cover_lookup_candidate_images()
        self._server.pasted_cover_save_gate.set()
        self._server.problematic_complete_list_gate.set()
        self._server.cover_lookup_gallery_gate.set()
        self._server.cover_lookup_cancel_gate.set()
        self._server.release_musicbrainz_hydration()
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)

    def manual_urls(self, cover_id: str) -> dict[str, str]:
        host, port = self._server.server_address[:2]
        base_url = f"http://{host}:{port}"
        return {
            "page": f"{base_url}/manual/{cover_id}",
            "cover": f"{base_url}/manual/{cover_id}/cover.jpg",
            "other_art": f"{base_url}/manual/{cover_id}/other-art.jpg",
        }


def _runtime_config() -> dict[str, object]:
    from config import APP_NAME, APP_VERSION, Config

    config = {key: value for key, value in vars(Config).items() if key.isupper()}
    config["APP_NAME"] = APP_NAME
    config["APP_VERSION"] = APP_VERSION
    return config


def seed_fixture_lastfm_timezone() -> None:
    from music_app.services.lastfm import load_lastfm_settings, save_lastfm_settings

    config = _runtime_config()
    settings = dict(load_lastfm_settings(config))
    mode = str(os.environ.get("ALBUM_HAVEN_E2E_LASTFM_TIMEZONE_MODE") or "").strip()
    if mode == "blank":
        settings.pop("user_timezone", None)
    else:
        settings["user_timezone"] = "America/Denver"
    save_lastfm_settings(config, settings)


def assert_production_runtime_configuration(
    config: dict[str, object],
    temp_root: Path,
    *,
    fixture_media_root: Path | None = None,
) -> None:
    from music_app.services.persistence_selection import select_runtime_persistence_adapter

    for seam_id in _REQUIRED_POSTGRES_SEAMS:
        selection = select_runtime_persistence_adapter(seam_id, config)
        if selection.effective_backend != "postgres":
            raise RuntimeError(
                f"Isolated E2E requires Postgres {seam_id} persistence; got {selection!r}."
            )
    for key in ("MUSIC_DIR", "DATA_DIR"):
        resolved = Path(str(config.get(key) or "")).expanduser().resolve(strict=False)
        if key == "MUSIC_DIR" and fixture_media_root is not None:
            if resolved != fixture_media_root.resolve(strict=True):
                raise RuntimeError(
                    f"Production runtime music path did not match the validated fixture media root: {resolved}"
                )
            continue
        try:
            resolved.relative_to(temp_root)
        except ValueError as exc:
            raise RuntimeError(f"Production runtime path escaped isolated temp root: {key}={resolved}") from exc
    expected_provider_groups = {
        "music_services",
        "manual_urls",
        "discogs",
        "cover_art_archive",
    }
    if set(config.get("COVER_PROVIDER_GROUPS") or ()) != expected_provider_groups:
        raise RuntimeError(
            "Isolated E2E production cover provider groups must resolve to the fixture-backed groups."
        )
    if set(config.get("ENABLED_MUSIC_SERVICES") or ()) != {"apple"}:
        raise RuntimeError(
            "Isolated E2E production music services must resolve to the fixture-backed Apple provider."
        )
    lastfm_root = urlparse(str(config.get("LASTFM_API_ROOT") or ""))
    if (
        config.get("LASTFM_API_KEY") != LASTFM_FAKE_API_KEY
        or config.get("LASTFM_API_SECRET") != LASTFM_FAKE_API_SECRET
        or lastfm_root.scheme != "http"
        or lastfm_root.hostname != "127.0.0.1"
        or lastfm_root.port is None
        or lastfm_root.path.rstrip("/") != "/lastfm"
    ):
        raise RuntimeError(
            "Isolated E2E Last.fm must use only the fixture-owned loopback provider credentials."
        )


def end_stop(original_failure: BaseException | None, cleanup_failure: BaseException | None, *,
             worker_killed: bool) -> None:
    """The last step of this process's stop, inside the `finally` of `main`. A requested shutdown arrives as
    SystemExit(0) (`install_shutdown_handlers`), so that is a stop without a failure; any other exception is
    the failure and keeps propagating. Without one, a failed cleanup is raised, and otherwise a worker that
    had to be killed ends the process with WORKER_KILLED_EXIT_CODE, on which the runner fails the run."""
    requested = isinstance(original_failure, SystemExit) and original_failure.code in (0, None)
    if original_failure is not None and not requested:
        return
    if cleanup_failure is not None and original_failure is None:
        raise cleanup_failure
    if worker_killed:
        sys.exit(WORKER_KILLED_EXIT_CODE)


def install_shutdown_handlers() -> None:
    def handle_shutdown(_signum: int, _frame: Any) -> None:
        raise SystemExit(0)

    for signal_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        signal_value = getattr(signal, signal_name, None)
        if signal_value is not None:
            signal.signal(signal_value, handle_shutdown)


def resolve_provider_port(cli_port: int | None, environment: dict[str, str] | None = None) -> int:
    if cli_port is not None:
        return int(cli_port)
    env = environment or os.environ
    base_url = str(env.get("PLAYWRIGHT_PROVIDER_BASE_URL") or "").strip()
    if base_url:
        parsed = urlparse(base_url)
        if parsed.port is not None:
            return parsed.port
    raw_port = str(env.get("PLAYWRIGHT_PROVIDER_PORT") or "").strip()
    if raw_port:
        return int(raw_port)
    raise RuntimeError("PLAYWRIGHT_PROVIDER_BASE_URL or PLAYWRIGHT_PROVIDER_PORT is required.")


def cleanup_isolated_database(*, lock_only: bool = False) -> None:
    setup_database_url, runtime_database_url = resolve_isolated_database_urls()
    database_lock = IsolatedDatabaseOwnershipLock(database_url=setup_database_url,
        **({"wait_seconds": 0} if lock_only else {}))
    database_lock.acquire()
    try:
        # The app was force-stopped: its backends may still be finishing their last queries, and the
        # next target cannot restore the database until they have left.
        end_sessions_of_exited_isolated_apps((setup_database_url, runtime_database_url))
        if not lock_only:
            reset_application_tables(setup_database_url)
    finally:
        database_lock.release()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=4173)
    parser.add_argument("--provider-port", type=int)
    parser.add_argument("--cleanup-only", action="store_true")
    parser.add_argument("--cleanup-lock-only", action="store_true")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--seed-all-functional-cover-misses", action="store_true")
    args = parser.parse_args()
    # Every connection this process opens names it, so a session that outlives a target can be traced
    # to its process (scripts/ci/functional-golden-image.py reports the sessions a restore waits on).
    os.environ["PGAPPNAME"] = f"{ISOLATED_APP_SESSION_PREFIX}{os.getpid()}"

    if args.cleanup_lock_only:
        cleanup_isolated_database(lock_only=True)
        return
    if args.cleanup_only:
        cleanup_isolated_database()
        return

    provider_port = resolve_provider_port(args.provider_port)
    _prepare_timing("modules-loaded")

    setup_database_url, runtime_database_url = resolve_isolated_database_urls()
    configured_temp_root = str(os.environ.get("ALBUM_HAVEN_E2E_TEMP_ROOT") or "").strip()
    preserve_on_shutdown = (
        str(os.environ.get("ALBUM_HAVEN_E2E_PRESERVE_ON_SHUTDOWN") or "").strip() == "1"
    )
    reuse_state = str(os.environ.get("ALBUM_HAVEN_E2E_REUSE_STATE") or "").strip() == "1"
    fixture_profile = str(
        os.environ.get("ALBUM_HAVEN_FIXTURE_PROFILE")
        or os.environ.get("ALBUM_HAVEN_E2E_FIXTURE_PROFILE")
        or ""
    ).strip()
    fixture_profile_mode = classify_fixture_profile_mode(fixture_profile)
    is_preloaded_fixture = fixture_profile_mode == "preloaded-release"
    temp_root = (
        Path(configured_temp_root).expanduser().resolve(strict=False)
        if configured_temp_root
        else Path(tempfile.mkdtemp(prefix=_TEMP_PREFIX))
    )
    temp_root.mkdir(parents=True, exist_ok=True)
    provider_service: ProviderFixtureService | None = None
    original_failure: BaseException | None = None
    cleanup_failure: Exception | None = None
    worker_supervisor = None
    worker_killed = False
    database_preparation_started = False
    database_lock = IsolatedDatabaseOwnershipLock(database_url=setup_database_url)
    try:
        install_shutdown_handlers()
        library_root = configure_isolated_environment(
            temp_root,
            runtime_database_url,
            provider_port,
            use_seeded_cover_misses=args.seed_all_functional_cover_misses,
        )
        _prepare_timing("environment")
        fixture_config = load_fixture_config()
        if is_preloaded_fixture:
            library_root = configure_preloaded_fixture()
            cover_specs = build_preloaded_synthetic_provider_cover_specs(library_root)
            artist_count = album_count = track_count = 0
        elif reuse_state:
            cover_specs = stage_real_cover_pool(
                fixture_config,
                library_root,
                reuse_existing=True,
            )
            if fixture_profile_requires_provider_storage_policy_fixture(fixture_profile):
                restore_reused_fixture09_user_owned_cover(library_root, cover_specs)
            artist_count = int(fixture_config.get("artistCount") or 0)
            album_count = artist_count * int(fixture_config.get("albumsPerArtist") or 0)
            track_count = album_count * int(fixture_config.get("tracksPerAlbum") or 0)
        else:
            cover_specs = stage_real_cover_pool(fixture_config, library_root)
            file_cache, loop_source, artist_count, album_count = build_file_cache(
                fixture_config,
                library_root,
                cover_specs,
            )
            materialize_rarity_fixture_tracks(library_root, file_cache)
            materialize_playback_start_fixture_tracks(library_root, file_cache)
            gapless_fixture = generate_gapless_playback_fixture_audio(library_root)
            register_gapless_playback_fixture(file_cache, gapless_fixture)
            gapless_manifest_path = temp_root / "app-data" / "gapless-playback-fixture.json"
            gapless_manifest_path.parent.mkdir(parents=True, exist_ok=True)
            gapless_manifest_path.write_text(
                json.dumps(gapless_fixture, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            materialize_fixture_track_files(file_cache, loop_source)
            track_count = len(file_cache)
        database_lock.acquire()
        _prepare_timing("fixture-staged-and-locked")
        if is_preloaded_fixture:
            persist_preloaded_fixture_library_root(setup_database_url, library_root)
        cover_cache_seeded: dict[str, float] = {}
        if fixture_profile == "functional-core":
            cover_cache_seeded = seed_functional_cover_search_cache(
                setup_database_url,
                preserve_provider_scenarios=not args.seed_all_functional_cover_misses,
            )
            _prepare_timing("cover-search-cache")
        if not is_preloaded_fixture and not reuse_state:
            database_preparation_started = True
            prepare_isolated_database(setup_database_url, runtime_database_url)
            persist_fixture_inventory(setup_database_url, library_root, file_cache)
            materialize_rating_scan_discovery_track(library_root, loop_source)
            seed_fixture_lastfm_timezone()
            _prepare_timing("database-prepared")

        if not reuse_state:
            seed_cover_lookup_local_inventory(setup_database_url, library_root)
            _prepare_timing("cover-lookup-inventory")

        if fixture_profile_requires_provider_storage_policy_fixture(fixture_profile):
            provider_storage_policy_spec = ensure_provider_storage_policy_cover_spec(cover_specs)
            persist_provider_storage_policy_candidates(
                setup_database_url,
                provider_port,
                provider_storage_policy_spec,
                fixture_profile=fixture_profile,
            )

        configure_performance_auth_environment(args.port)
        provision_performance_auth_owner(runtime_database_url, seed_expanded_artist_tree=True)
        _prepare_timing("auth-owner")

        if args.prepare_only:
            print(
                f"Prepared Album Haven generated fixture with {artist_count} artists, "
                f"{album_count} albums, and {track_count} tracks.",
                flush=True,
            )
            return

        provider_service = ProviderFixtureService(
            provider_port,
            cover_specs,
            cover_cache_database_url=setup_database_url,
            cover_cache_seeded=cover_cache_seeded,
            derivative_root=temp_root / "provider-artwork",
        )
        provider_service.start()
        _prepare_timing("provider-started")

        from music_app import create_asgi_app

        fixture_media_root = library_root if is_preloaded_fixture else None
        assert_production_runtime_configuration(
            _runtime_config(), temp_root, fixture_media_root=fixture_media_root
        )
        app = create_asgi_app()
        _prepare_timing("app-created")
        from tests.e2e.support.playback_handover_reset import PlaybackHandoverReset

        handover_reset = PlaybackHandoverReset(app.state.playback_pcm_registry.handover)
        provider_service.attach_playback_handover_reset(handover_reset)
        assert_production_runtime_configuration(
            app.state.config, temp_root, fixture_media_root=fixture_media_root
        )
        provider_service.gate_pasted_cover_saves()
        # A restored fixture database runs the deploy step, as a production server does before
        # it serves (0188, 0268); tests then start on ready indexes, outside their own time limits.
        from tests.e2e.support.isolatedPostgres import prepare_app_to_serve

        prepare_app_to_serve(app, os.environ.get("ALBUM_HAVEN_E2E_DEPLOY_STEP") or "complete")
        _prepare_timing("deploy-step")
        provider_service.gate_problematic_complete_list()
        provider_service.gate_cover_lookup_gallery()
        provider_service.gate_cover_lookup_cancel()
        provider_service.defer_library_loose_tracks_answers()
        print(
            f"Album Haven production E2E app listening on http://127.0.0.1:{args.port} "
            f"with {artist_count} artists, {album_count} albums, {track_count} tracks, "
            f"and provider fixtures on http://127.0.0.1:{provider_port}",
            flush=True,
        )
        # Worker mode (ALBUM_HAVEN_BACKGROUND_MODE=worker): the worker runs beside web as it would under a
        # production launcher, on this process's environment. It is this process's child in a kill-on-close
        # job, so the runner's stop and its survivor check cover it. None in the default in-process mode.
        from music_app.worker.supervisor import start_worker_supervisor

        worker_log_path = temp_root / "background-worker.log"
        worker_supervisor = start_worker_supervisor(app.state.config, source=ROOT, stderr_path=worker_log_path)
        import uvicorn

        uvicorn.run(handover_reset.asgi(app), host="127.0.0.1", port=args.port, log_level="warning")
    except BaseException as exc:
        original_failure = exc
        raise
    finally:
        _shutdown_timing("server-stopped")
        if worker_supervisor is not None:
            try:
                # The runner allows this whole process 15 s to stop, so the worker gets 8 s. A worker still inside
                # a full rescan may not exit in that time; the supervisor then kills it and its log is printed.
                worker_exit = worker_supervisor.stop(timeout_seconds=8.0)
                # One line in every run's log: whether the worker exited by itself (0) or had to be killed.
                worker_stop = {'exit': worker_exit, 'exitedByItself': worker_exit == 0}
                print(f"[isolated-app-worker-stop] {json.dumps(worker_stop)}", file=sys.stderr, flush=True)
                worker_killed = worker_exit != 0
                # The worker's own log names why it was killed, or at which step a clean stop met it; the temp root
                # is removed below.
                log_tail = worker_log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                log_tail = log_tail[-40:] if worker_killed else log_tail[-8:]
                print(f"Background worker exited with {worker_exit}:\n" + "\n".join(log_tail), file=sys.stderr)
            except Exception as cleanup_exc:
                cleanup_failure = cleanup_exc
                if original_failure is not None:
                    print(f"Background worker cleanup failed: {cleanup_exc}", file=sys.stderr)
            _shutdown_timing("worker-stopped")
        if provider_service is not None:
            try:
                provider_service.stop()
            except Exception as cleanup_exc:
                cleanup_failure = cleanup_exc
                if original_failure is not None:
                    print(f"Provider fixture cleanup failed: {cleanup_exc}", file=sys.stderr)
        _shutdown_timing("provider-stopped")
        if database_preparation_started and not preserve_on_shutdown:
            try:
                reset_application_tables(setup_database_url)
            except Exception as cleanup_exc:
                if cleanup_failure is None:
                    cleanup_failure = cleanup_exc
                if original_failure is not None:
                    print(f"Post-run isolated database cleanup failed: {cleanup_exc}", file=sys.stderr)
        if not preserve_on_shutdown:
            shutil.rmtree(temp_root, ignore_errors=True)
        _shutdown_timing("data-cleaned")
        try:
            database_lock.release()
        except Exception as cleanup_exc:
            if cleanup_failure is None:
                cleanup_failure = cleanup_exc
            if original_failure is not None:
                print(f"Isolated database lock cleanup failed: {cleanup_exc}", file=sys.stderr)
        _shutdown_timing("lock-released")
        end_stop(original_failure, cleanup_failure, worker_killed=worker_killed)


if __name__ == "__main__":
    main()
