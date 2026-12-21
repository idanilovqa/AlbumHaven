"""An artist's Discogs identity by its MusicBrainz link or its albums' Discogs matches.
Nothing calls Discogs."""
from __future__ import annotations

from datetime import datetime, timezone

from music_app.services.discogs_artist_identity import DiscogsArtistIdentityProcessor, decide_identity

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


def test_a_musicbrainz_link_is_taken_as_it_is():
    assert decide_identity(musicbrainz_link=11, credited=[], current=None) == {
        "discogs_artist_id": 11, "source": "musicbrainz_relationship", "certainty_tier": None,
        "uncertain_evidence": None, "conflicting_discogs_artist_id": None}


def test_without_a_link_the_one_discogs_artist_every_matched_release_credits_is_derived_and_marked():
    assert decide_identity(musicbrainz_link=None, credited=[12, 12, 12], current=None) == {
        "discogs_artist_id": 12, "source": "album_matches", "certainty_tier": "cautious",
        "uncertain_evidence": ["derived_from_album_matches"], "conflicting_discogs_artist_id": None}


def test_several_credited_artists_or_only_various_derive_nothing():
    assert decide_identity(musicbrainz_link=None, credited=[12, 13], current=None) is None
    assert decide_identity(musicbrainz_link=None, credited=[194], current=None) is None
    assert decide_identity(musicbrainz_link=None, credited=[], current=None) is None


def test_a_link_and_albums_naming_another_artist_keep_the_link_with_a_conflict_flag():
    row = decide_identity(musicbrainz_link=11, credited=[12], current=None)
    assert (row["discogs_artist_id"], row["conflicting_discogs_artist_id"]) == (11, 12)


def test_an_identity_another_path_stored_is_never_replaced_only_flagged():
    fallback = {"discogs_artist_id": 20, "source": "discogs_fallback", "certainty_tier": None,
                "uncertain_evidence": None, "conflicting_discogs_artist_id": None}
    row = decide_identity(musicbrainz_link=None, credited=[12], current=fallback)
    assert row == {**fallback, "conflicting_discogs_artist_id": 12}
    assert decide_identity(musicbrainz_link=None, credited=[12], current=row) is None, "flagged once"
    linked = {**fallback, "source": "musicbrainz_relationship"}
    assert decide_identity(musicbrainz_link=None, credited=[12], current=linked)["discogs_artist_id"] == 20


def test_a_derived_identity_gives_way_to_a_musicbrainz_link_and_an_unchanged_one_writes_nothing():
    derived = decide_identity(musicbrainz_link=None, credited=[12], current=None)
    assert decide_identity(musicbrainz_link=11, credited=[], current=derived)["source"] == "musicbrainz_relationship"
    assert decide_identity(musicbrainz_link=None, credited=[12], current=derived) is None


class _Repository:
    def __init__(self, context):
        self.context, self.stored, self.finished = context, [], []

    def claim_due_job(self, **_options):
        return {"id": 5, "attempt_count": 0} if not self.finished else None

    def load_context(self, **_options):
        return self.context

    def store(self, **kwargs):
        self.stored.append(kwargs)

    def finish(self, **kwargs):
        self.finished.append(kwargs)


class _Discogs:
    def __init__(self, classification="complete"):
        self.asked, self.classification = [], classification

    def artist(self, artist_id):
        self.asked.append(artist_id)
        if self.classification != "complete":
            return {"classification": self.classification}
        return {"classification": "complete", "artist": {"id": artist_id, "name": "Vela", "real_name": None,
                                                         "name_variations": [], "aliases": []}}


def test_an_unknown_discogs_artist_is_fetched_once_and_a_known_one_not_at_all():
    for known, asked in (([], [11]), ([11], [])):
        repository, discogs = _Repository({"musicbrainz_link": 11, "credited": [], "known_ids": known}), _Discogs()
        result = DiscogsArtistIdentityProcessor(repository=repository, discogs=discogs, now=lambda: NOW).process_next(
            worker_id="w")
        assert result["stored"] and discogs.asked == asked
        assert repository.stored[0]["row"]["source"] == "musicbrainz_relationship"
        assert (repository.stored[0]["artist"] or {}).get("id") == (11 if asked else None)


def test_discogs_rate_limiting_waits_and_stores_nothing():
    repository = _Repository({"musicbrainz_link": 11, "credited": [], "known_ids": []})
    result = DiscogsArtistIdentityProcessor(repository=repository, discogs=_Discogs("rate_limited"),
                                            now=lambda: NOW).process_next(worker_id="w")
    assert result["state"] == "retry_wait" and repository.stored == []


def test_a_new_musicbrainz_match_or_found_discogs_albums_queue_the_artists_identity_and_it_runs_when_idle():
    from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

    queued, calls = [], []

    class Step:
        def __init__(self, name, result):
            self.name, self.result = name, result

        def process_next(self, **_options):
            calls.append(self.name)
            return self.result

        def queue_discogs_found(self, local_artist_id):
            pass

        def queue_artist(self, local_artist_id):
            queued.append((self.name, local_artist_id))

    idle = {"processed": False}
    identity = Step("identity", idle)
    matched = MusicBrainzEnrichmentChain(Step("artists", {"processed": True, "state": "succeeded", "local_artist_id": 7}),
                                         Step("albums", idle), discogs_identity_processor=identity)
    matched.process_next(worker_id="w")
    assert queued == [("albums", 7), ("identity", 7)]

    queued.clear()
    calls.clear()
    lookups = Step("lookups", {"processed": True, "state": "succeeded", "found": 2, "local_artist_id": 8})
    MusicBrainzEnrichmentChain(Step("artists", idle), Step("albums", idle), album_discogs_processor=lookups,
                               discogs_identity_processor=identity).process_next(worker_id="w")
    assert queued == [("identity", 8)]
    calls.clear()
    MusicBrainzEnrichmentChain(Step("artists", idle), Step("albums", idle), album_discogs_processor=Step("lookups", idle),
                               discogs_identity_processor=identity).process_next(worker_id="w")
    assert calls == ["artists", "albums", "lookups", "identity"]


def test_an_unchanged_identity_whose_artist_was_never_read_is_fetched_once_and_its_genres_refreshed():
    """Discogs stands in for MusicBrainz in the Gallery header: an identity stored before the artist's
    country was kept has its artist record read once; every run stores, so the header's genres follow."""
    current = {"discogs_artist_id": 11, "source": "musicbrainz_relationship", "certainty_tier": None,
               "uncertain_evidence": None, "conflicting_discogs_artist_id": None}
    for known, asked in (([], [11]), ([11], [])):
        repository, discogs = _Repository({"musicbrainz_link": 11, "credited": [], "known_ids": known,
                                           "current": current}), _Discogs()
        result = DiscogsArtistIdentityProcessor(repository=repository, discogs=discogs, now=lambda: NOW).process_next(
            worker_id="w")
        assert result["state"] == "succeeded" and discogs.asked == asked
        assert repository.stored[0]["row"] is None
        assert (repository.stored[0]["artist"] or {}).get("id") == (11 if asked else None)
