"""0465's partial index names the bonus-disc decisions exactly as the queries do, so the planner can use it."""
from __future__ import annotations

import re
from pathlib import Path

from music_app.services.musicbrainz_corrections_postgres import _bonus_decision_sql

MIGRATION = Path(__file__).resolve().parents[2] / "migrations" / "postgres" / "0465_index_musicbrainz_bonus_disc_decisions.sql"


def test_the_bonus_disc_index_predicate_is_the_queries_own():
    index = re.search(r"\bwhere\s+(.*?);", MIGRATION.read_text(encoding="utf-8"), re.S).group(1)
    queried = _bonus_decision_sql("decision").replace("decision.", "")
    assert " ".join(index.split()) == " ".join(queried.split()).removeprefix("(").removesuffix(")")
