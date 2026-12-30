"""Every SQL constant of the corrections repository, prepared on a real migrated database: a name one of them never joined is
found here, whichever page or save uses it. Nothing is run."""
import re

from music_app.services import musicbrainz_corrections_postgres as corrections
from tests.e2e.support import isolatedPostgres
from tests.py.test_musicbrainz_release_identity_postgres import _seed

# Put inside other statements, or finished where they are used: no statement by themselves.
PARTS = frozenset("""
    COMPARED_TRACK_SQL KEPT_SQL MEASURING_PROGRESS_SQL _WRITES_AUTOMATIC_SQL _WRITE_GROUP_SQL _CLEARED_SQL _WRITTEN_SQL _STATE_SQL
    _RESEARCH_RELEASE_SQL _BONUS_DISCS_SQL _BONUS_DISC_WAITING_SQL _NOT_LEFT_BEHIND_SQL _FOREIGN_FOLDERS_SQL _ALBUM_FOLDERS_SQL
    _ONE_FILE_INPUT_SQL _FILE_RUNS_SQL _WRITTEN_CUE_INPUT_SQL _SEVERAL_FILES_INPUT_SQL _RELEASE_GROUP_TITLE_SQL _ARTIST_MBID_SQL
    _OTHER_DISCS_LOCAL_SQL _EDITION_TITLES_SQL _NEEDS_CORRECTION_SQL _KEYED_SUMMARIES_SQL _SUMMARY_TOTAL_SQL _LISTED_SQL _DECIDED_SQL
    _CHOSEN_COLUMNS_SQL _RECORD_DECISION_SQL _RECORD_CLEAR_SQL _CLEAR_DECISION_SQL _QUEUE_STATE_SQL _ALBUM_OWN_FIELDS_SQL
    _CHOSEN_ROWS_SQL _CHOSEN_SECTION_SQL _BEHIND_PROOF_SQL
""".split())
_TIMESTAMPTZ = 1184
_TYPE_UNKNOWN = "42P18"  # A parameter whose type only its value gives: found after every name was.


def _refused(connection, statement: str) -> str | None:
    """Why Postgres cannot prepare it. ``%(name)s`` becomes its numbered parameter."""
    names: list[str] = []

    def numbered(found: re.Match) -> str:
        if found[0] == "%%":
            return "%"
        if found[1] not in names:
            names.append(found[1])
        return f"${names.index(found[1]) + 1}"

    text = re.sub(r"%%|%\((\w+)\)s", numbered, statement)
    types = [_TIMESTAMPTZ if name.endswith("_at") else 0 for name in names]
    answer = connection.pgconn.prepare(b"", text.encode(), types)
    code = answer.error_field(67)  # PG_DIAG_SQLSTATE
    return None if code is None or code.decode() == _TYPE_UNKNOWN else answer.error_message.decode().strip()


def test_postgres_accepts_every_statement_of_the_corrections_repository(monkeypatch):
    setup_url, *_rest = _seed(monkeypatch)
    statements = {name: value for name, value in vars(corrections).items() if name.endswith("_SQL") and isinstance(value, str)}
    assert PARTS <= statements.keys()
    with isolatedPostgres._connect(setup_url) as connection:
        connection.autocommit = True
        refused = {name: why for name, value in statements.items() if (why := _refused(connection, value))}
    assert {name: why for name, why in refused.items() if name not in PARTS} == {}
    assert PARTS - refused.keys() == set(), "a statement of its own is no part"
