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
    # A waiting song value asks by key whether its album's match is certain: the corrections' own rule, not a column's
    # read of the decision.
    decisions = (statement.count("library.local_album_musicbrainz_releases")
                 - statement.count("library.local_album_musicbrainz_releases certain"))
    # The other read is the album this one is a bonus disc of, by its release group.
    assert (decisions, statement.count("library.local_album_musicbrainz_releases main_decision")) == (2, 1)
    # The albums joined to it, which may name their discs, are found from the album's own row, read once for them all.
    assert browse._ALBUM_DECISION_CTE.count("library.local_albums") == 1
    # The rule for an album of loose tracks alone asks for one such file and for no other file.
    assert statement.count("decision.decision_source = 'automatic'") == 1


def test_an_album_of_loose_tracks_alone_shows_no_release_no_pages_and_none_of_its_series():
    """Each column that comes from the album's decision reads its scope from the statement's one decision read."""
    scoped = {
        "_ALBUM_RELEASE_COLUMN": "where decision.state <> 'unresolved' and not decision.out_of_scope)",
        "_ALBUM_PAGES_COLUMN": "left join album_decision decision on not decision.out_of_scope",
        "_ALBUM_SERIES_COLUMN": "and not exists (select 1 from album_decision decision where decision.out_of_scope))",
    }
    for column, condition in scoped.items():
        assert condition in " ".join(getattr(browse, column).split()), column
    assert "from library.local_album_musicbrainz_series membership" in browse._ALBUM_SERIES_COLUMN


def test_one_setting_keeps_the_plans_of_both_large_statements(monkeypatch):
    """Postgres plans them longer than it runs them. The setting ends with the page's transaction: no second one, and
    none to take it back."""
    from contextlib import nullcontext

    sent = []

    class Connection:
        def execute(self, statement, params=None, *, prepare=None):
            sent.append((statement, prepare))
            return type("Rows", (), {"fetchall": staticmethod(list)})

    repository = browse.PostgresLibraryBrowseRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://unused"})
    monkeypatch.setattr(repository, "_connect_to_database", lambda: nullcontext(Connection()))
    repository.plan_album_detail_statements()

    assert len(sent) == 3, [statement[:60] for statement, _prepare in sent]
    assert sent[0][0] == "set local plan_cache_mode = force_generic_plan"
    assert "file_mixed_album_folder" in sent[1][0] and "album_decision" in sent[2][0]
    assert [prepare for _statement, prepare in sent[1:]] == [True, True]
