"""Album Details shows the bonus songs a bonus-only join put on an album apart from the album's own songs: as the
edition's bonus disc, as a headed subsection (four or more), or closing the track list (one to three). Never
inside a main disc's list. Pure: the stored rows of a join and the album's track rows."""
from __future__ import annotations

from music_app.services import library_browse_postgres as browse

EDITION = "00000000-0000-4000-8000-000000000016"


def _joined(count, **facts):
    # The bonus album's files are tagged 1..count, as the main album's own first songs are.
    return [{"path": f"Orrin Vale/Glasswork Bonus/{number:02d}.mp3", "join_id": 5, "release_mbid": EDITION,
             "position": 11 + number, "bonus_disc": None, "disc_title": None, "edition": None, **facts}
            for number in range(1, count + 1)]


def _album(joined, main=11):
    rows = [{"path": f"Orrin Vale/Glasswork/{number:02d}.mp3", "disc_number": None, "track_number": number}
            for number in range(1, main + 1)]
    rows += [{"path": item["path"], "disc_number": None, "track_number": index}
             for index, item in enumerate(joined, start=1)]
    return {"track_rows": rows}


def _shown(joined, main=11):
    album = browse._apply_track_sections(_album(joined, main), browse.joined_bonus_placements(joined))
    return [row for row in album["track_rows"] if "Bonus" in row["path"]], album["track_rows"][:main]


def test_a_bonus_disc_of_the_edition_is_its_own_disc_named_by_the_edition_or_bonus_disc():
    bonus, main = _shown(_joined(4, bonus_disc=2))
    assert [row["edition_disc"] for row in bonus] == [{"number": 2, "title": "Bonus Disc"}] * 4
    assert not any(row.get("section") or row.get("release_set") for row in bonus)
    assert not any(row.get("edition_disc") or row.get("release_set") or row.get("section") for row in main)

    named, _main = _shown(_joined(4, bonus_disc=2, disc_title=" Harbour Sessions "))
    assert [row["edition_disc"] for row in named] == [{"number": 2, "title": "Harbour Sessions"}] * 4


def test_a_bonus_disc_the_edition_does_not_name_bears_its_album_s_own_name_or_bonus_disc():
    for bonus_title, shown in (("Bonus EP", "Bonus EP"), ("Glasswork Bonus Disc", "Bonus Disc"),
                               ("GLASSWORK", "Bonus Disc"), (None, "Bonus Disc")):
        bonus, _main = _shown(_joined(4, bonus_disc=2, bonus_title=bonus_title, main_title="Glasswork"))
        assert [row["edition_disc"]["title"] for row in bonus] == [shown] * 4
        assert [row.get("named_disc", False) for row in bonus] == [shown == "Bonus EP"] * 4


def test_a_disc_without_a_name_of_its_own_gets_none_when_its_main_album_is_called_otherwise_later():
    for bonus_title, title, shown in (("Glasswork Bonus Disc", "Glass Works", "Bonus Disc"),
                                      ("Night Ferry", "Glass Works", "Night Ferry"),
                                      ("Night Ferry", "Night Ferry", "Bonus Disc")):
        bonus, _main = _shown(_joined(4, bonus_disc=2, bonus_title=bonus_title, main_title=title,
                                      joined_under="Glasswork"))
        assert [row["edition_disc"]["title"] for row in bonus] == [shown] * 4


def test_a_disc_with_a_name_of_its_own_bears_that_name_and_never_bonus_disc_beside_it():
    for own, edition, shown in (
            ("Lantern Sessions", "Bonus Disc", "Lantern Sessions"),
            ("Lantern Sessions", "Lanternes", "Lantern Sessions"),
            ("Lantern Sessions (Bonus Disc)", None, "Lantern Sessions"),
            ("Lantern Sessions [Bonus CD]", "Bonus CD", "Lantern Sessions"),
            ("The Glasswork Tapes", None, "The Glasswork Tapes"),
            ("Glasswork (Bonus Disc)", "Harbour Sessions", "Harbour Sessions"),
            ("Glasswork (Deluxe Edition)", None, "Bonus Disc")):
        bonus, _main = _shown(_joined(4, bonus_disc=2, bonus_title=own, disc_title=edition, main_title="Glasswork"))
        assert [row["edition_disc"]["title"] for row in bonus] == [shown] * 4, own


def test_a_disc_is_named_by_what_follows_its_number_or_by_its_part_of_a_common_title():
    for own, main, tag, shown in (
            ("Glasswork - Cd2 - Live In Marrow", "Glasswork - Cd1", None, "Live In Marrow"),
            ("Ember/Ash", "Ember/Ash", "Ash", "Ash"),
            ("Ember/Ash", "Ember/Ash", "Deluxe Edition", "Bonus Disc"),
            ("Glasswork", "Glasswork", "Remastered", "Bonus Disc")):
        bonus, _main = _shown(_joined(4, bonus_disc=2, bonus_title=own, main_title=main, edition=tag))
        assert [row["edition_disc"] for row in bonus] == [{"number": 2, "title": shown}] * 4, own


def test_without_an_edition_the_songs_stand_in_the_order_of_their_own_numbers():
    joined = [{**item, "position": None, "release_mbid": None, "track_number": number}
              for item, number in zip(_joined(4), (14, 12, 15, 13))]
    bonus, _main = _shown(joined)
    assert [row["joined_position"] for row in bonus] == [3, 1, 4, 2]


def test_four_or_more_loose_bonus_songs_stand_under_a_heading_in_capitals_after_the_album_s_songs():
    # Four songs the matched edition lists after the album's eleven.
    bonus, main = _shown(_joined(4, edition="Deluxe Edition"))
    assert [row["section"] for row in bonus] == ["DELUXE EDITION BONUS TRACKS"] * 4
    assert all(row["release_set"] and row["edition_release_mbid"] == EDITION for row in bonus)
    assert not any(row.get("edition_disc") for row in bonus)
    assert not any(row.get("release_set") or row.get("section") for row in main)

    unnamed, _main = _shown(_joined(5))
    assert [row["section"] for row in unnamed] == ["BONUS FROM ANOTHER EDITION"] * 5


def test_one_to_three_loose_bonus_songs_close_the_track_list_without_a_heading():
    for count in (1, 2, 3):
        bonus, main = _shown(_joined(count, edition="Deluxe Edition"))
        assert [row["section"] for row in bonus] == [""] * count
        assert all(row["release_set"] for row in bonus)
        assert not any(row.get("release_set") or row.get("section") for row in main)


def test_each_join_of_an_album_is_placed_by_its_own_songs_in_the_edition_s_order():
    first = list(reversed(_joined(4, edition="Deluxe Edition")))
    second = [{**item, "join_id": 6, "path": item["path"].replace("Bonus", "Bonus Live"), "edition": None}
              for item in _joined(2)]
    placed = browse.joined_bonus_placements(first + second)
    assert [item["path"][-6:-4] for item in placed[:4]] == ["01", "02", "03", "04"]
    assert [item["section"] for item in placed] == ["DELUXE EDITION BONUS TRACKS"] * 4 + [""] * 2


def test_each_joined_song_is_marked_with_its_place_in_the_edition_s_order():
    # Files tagged 1 to 4 that the edition lists in another order.
    joined = _joined(4)
    for item, position in zip(joined, (14, 12, 15, 13)):
        item["position"] = position
    bonus, main = _shown(joined)
    assert [(row["track_number"], row["joined_position"]) for row in bonus] == [(1, 3), (2, 1), (3, 4), (4, 2)]
    assert all(row["joined_bonus"] for row in bonus) and not any(row.get("joined_bonus") for row in main)


def test_the_album_s_detail_statement_reads_an_applied_join_s_songs_by_the_main_album_s_key():
    sql = " ".join(browse._ALBUM_PAGES_COLUMN.split())
    assert "'joined_rows', joined.rows" in sql
    # Read without a MusicBrainz or Discogs release too: a join needs no edition.
    assert "or joined.rows <> '[]'::jsonb then jsonb_build_object(" in sql
    assert ("where joins.library_id = album.library_id and joins.main_album_key = album.album_key "
            "and joins.state = 'joined' and joins.applied_at is not null") in sql
    # Only songs on this album's row: one the user moved elsewhere is that album's.
    assert "joined_track.id = song.track_id and joined_track.album_id = album.id" in sql
