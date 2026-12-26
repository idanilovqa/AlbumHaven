"""The one statement behind Album Details' MusicBrainz and Discogs blocks reads the album's release decision once."""
from __future__ import annotations

from music_app.services import library_browse_postgres as browse


class _Recording:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, statement, params=None, **_options):
        if params is not None:
            self.statements.append(" ".join(statement.split()))
        return self

    def fetchall(self):
        return []


def test_album_details_read_the_release_decision_and_the_loose_tracks_rule_once():
    connection = _Recording()
    assert browse._album_musicbrainz_detail(connection, 1, credit_keys=["amberline"]) == {}
    [statement] = connection.statements
    decisions = statement.count("library.local_album_musicbrainz_releases")
    # The other read is the album this one is a bonus disc of, by its release group.
    assert (decisions, statement.count("library.local_album_musicbrainz_releases main_decision")) == (2, 1)
    # The rule for an album of loose tracks alone asks for one such file and for no other file.
    assert statement.count("decision.decision_source = 'automatic'") == 1
