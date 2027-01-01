"""The entries of memberships MusicBrainz lacks: held back by the code's own switch, then one per band and member."""
from __future__ import annotations

from music_app.services import missing_relationships, musicbrainz_problem_labels as labels, problematic_index

BAND, MEMBER = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


class Connection:
    def __init__(self, *rows):
        self.rows, self.asked = list(rows), []

    def execute(self, _statement, params=None):
        self.asked.append(params)
        return self

    def fetchall(self):
        return self.rows


def _row(**values):
    return {"library_id": 1, "band_discogs_id": 90, "member_discogs_id": 82, "band_mbid": BAND, "member_mbid": MEMBER,
            "band_name": "Tidewater", "member_name": "Ada Birk", "band_kind": "Group", "active": None, **values}


def test_nothing_is_read_or_listed_while_the_label_is_held_back():
    connection = Connection(_row())
    assert missing_relationships.LISTED is False
    assert missing_relationships.relationship_items(connection, 1) == []
    assert missing_relationships.relationship_items(connection, 1, ["90:82"]) == []
    assert missing_relationships.relationship(connection, 90, 82) is None, "nor is its edit prepared"
    assert connection.asked == []


def test_the_marked_pairs_are_read_in_one_statement_and_orchestras_are_left_out(monkeypatch):
    monkeypatch.setattr(missing_relationships, "LISTED", True)
    connection = Connection(_row(), _row(band_discogs_id=91, band_name="Tidewater Orchestra", band_kind="Orchestra"))
    [item] = missing_relationships.relationship_items(connection, 1, ["90:82", "91:82"])
    assert connection.asked == [{"library_id": 1, "bands": [90, 91], "members": [82, 82]}]
    assert item["key"] == "missing-relationship::90:82" and item["relationship"]["former"] is False
    assert item["problem_reasons"] == [labels.MISSING_RELATIONSHIP_LABEL]
    assert missing_relationships.relationship_items(connection, 1, []) == [] and len(connection.asked) == 1


def test_an_edit_is_prepared_from_its_one_pair_and_never_for_an_orchestra(monkeypatch):
    monkeypatch.setattr(missing_relationships, "LISTED", True)
    connection = Connection(_row())
    assert missing_relationships.relationship(connection, 90, 82) == _row()
    assert connection.asked == [{"bands": [90], "members": [82]}]
    assert missing_relationships.relationship(Connection(_row(band_kind="Orchestra")), 90, 82) is None
    assert missing_relationships.relationship(Connection(), 90, 82) is None


def test_an_entry_is_found_by_either_name_and_belongs_to_the_library_owner(monkeypatch):
    monkeypatch.setattr(missing_relationships, "LISTED", True)
    [row] = problematic_index._relationship_rows(Connection(_row()), 1, [{"source_identity": "90:82"}])
    assert "tidewater" in row["search_text"] and "ada birk" in row["search_text"]
    assert (row["album_id"], row["root_id"]) == (None, None)
    assert labels.owner_reasons([labels.MISSING_RELATIONSHIP_LABEL], False) == []
    assert labels.owner_reasons([labels.MISSING_RELATIONSHIP_LABEL], True) == ["MBID: Missing relationship"]
    assert f"'{labels.RELATIONSHIP_ENTITY_KIND}'" in labels.PAGE_OWNER_FILTER
