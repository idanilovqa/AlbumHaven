"""The relation pass reads separation tracks only for keyed batches (album separation, 0422)."""
from __future__ import annotations


def test_a_whole_journal_replay_reads_no_separation_tracks_and_a_keyed_batch_reads_its_own():
    """A library-wide replay may name every album: aggregating their tracks spilled the fixture database's
    disk. Separation for a whole library is the regroup backfill's; a keyed batch reads its albums' families."""
    from music_app.services.scoped_relation_projection import separation_tracks_select

    assert separation_tracks_select("%(album_ids)s", whole_journal=True) == "null::jsonb"
    keyed = separation_tracks_select("%(album_ids)s", whole_journal=False)
    assert "jsonb_agg" in keyed and "id = any(%(album_ids)s)" in keyed
