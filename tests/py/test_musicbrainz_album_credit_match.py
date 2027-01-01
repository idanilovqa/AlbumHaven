"""An artist whose matched albums all credit one MusicBrainz artist is matched to it (Delivery 2)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_album_credit_match import VARIOUS_ARTISTS_MBID, credited_artist, is_generic_artist
from music_app.services.musicbrainz_enrichment import MusicBrainzArtistEnrichmentProcessor
from music_app.services.musicbrainz_enrichment_worker import MusicBrainzEnrichmentChain

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
AMBER = "00000000-0000-4000-8000-0000000000a1"
OTHER = "00000000-0000-4000-8000-0000000000a2"


def _album(album_id, *credits, release=None, songs=2):
    """``credits``: (MBID, credited name) pairs, in credit order; ``songs``: its distinct track titles."""
    return {"local_album_id": album_id, "local_title": f"Album {album_id}", "songs": songs,
            "release_group_mbid": f"00000000-0000-4000-8000-00000000{album_id:04d}",
            "release_mbid": release or f"00000000-0000-4000-8000-0000000{album_id:05d}",
            "credits": [{"artist_mbid": mbid, "name": name, "artist_name": name,
                         "join_phrase": " & " if index < len(credits) - 1 else ""}
                        for index, (mbid, name) in enumerate(credits)]}


def _automatic(state):
    return {"state": state, "decision_source": "automatic"}


AMBERLINE = (AMBER, "Amberline")


@pytest.mark.parametrize("match", [None, _automatic("pending"), _automatic("not_found"),
                                   _automatic("ambiguous"), _automatic("manual_review")])
def test_albums_that_all_credit_one_artist_match_an_artist_without_a_confident_match(match):
    found = credited_artist(match, [_album(1, AMBERLINE), _album(2, AMBERLINE)])

    assert found["artist_mbid"] == AMBER
    assert [album["local_album_id"] for album in found["album_evidence"]] == [1, 2]
    assert found["album_evidence"][0]["release_mbid"] == _album(1)["release_mbid"]


@pytest.mark.parametrize("match", [_automatic("matched"), _automatic("per_album"), _automatic("conflict"),
                                   {"state": "not_found", "decision_source": "manual"}])
def test_a_confident_disputed_or_manual_match_is_left_alone(match):
    assert credited_artist(match, [_album(1, AMBERLINE)]) is None


def test_albums_crediting_different_artists_leave_the_artist_as_it_is():
    assert credited_artist(None, [_album(1, AMBERLINE), _album(2, (OTHER, "Amberline"))]) is None


def test_a_featured_or_duet_credit_names_two_artists_and_does_not_count():
    assert credited_artist(None, [_album(1, AMBERLINE), _album(2, AMBERLINE, (OTHER, "Guest"))]) is None


def test_the_artist_every_album_credits_under_the_local_name_is_it_whoever_is_credited_beside():
    # A composer's albums credit the orchestra and its conductor too, the same on each.
    players = ((OTHER, "Harbour Philharmonic"), ("00000000-0000-4000-8000-0000000000a3", "Ilse Varn"))
    albums = [_album(1, AMBERLINE, *players), _album(2, AMBERLINE, *players)]
    assert credited_artist(None, albums) is None, "without the local name the credit names three"
    found = credited_artist(_automatic("manual_review"), albums, "Amberline")
    assert found["artist_mbid"] == AMBER and [item["local_album_id"] for item in found["album_evidence"]] == [1, 2]
    assert credited_artist(None, [_album(1, AMBERLINE), _album(2, AMBERLINE, (OTHER, "Guest"))],
                           "Amberline")["artist_mbid"] == AMBER

    # Not one of them, and not two of them, is the artist under another name.
    assert credited_artist(None, albums, "Someone Else") is None
    assert credited_artist(None, [_album(1, AMBERLINE, (OTHER, "Amberline"))], "Amberline") is None
    assert credited_artist(None, [_album(1, AMBERLINE, *players), _album(2, *players)], "Amberline") is None
    assert credited_artist(None, albums, "Amberline & Harbour Philharmonic") is None, "a collaboration is its parts"


def test_no_credited_album_or_various_artists_is_no_evidence():
    assert credited_artist(None, []) is None
    assert credited_artist(None, [_album(1)]) is None
    assert credited_artist(None, [_album(1, (VARIOUS_ARTISTS_MBID, "Various Artists"))]) is None


def test_an_album_without_a_credit_is_neither_evidence_nor_disagreement():
    found = credited_artist(None, [_album(1, AMBERLINE), _album(2)])

    assert [album["local_album_id"] for album in found["album_evidence"]] == [1]


def test_a_collaboration_whose_albums_all_credit_one_member_matches_that_member():
    # The rule: every such artist is matched, and stays to confirm in Problematic Files.
    assert credited_artist(None, [_album(1, AMBERLINE)])["artist_mbid"] == AMBER


class Repository:
    def __init__(self, evidence, undone_mbid=None, local_name="Amberline", unconfirmed_mbid=None):
        self.evidence, self.undone_mbid, self.local_name, self.recorded = evidence, undone_mbid, local_name, []
        self.unconfirmed_mbid, self.settled = unconfirmed_mbid, []

    def load_album_credit_evidence(self, *, local_artist_id):
        match, albums = self.evidence
        return {"match": match, "albums": albums, "undone_mbid": self.undone_mbid, "local_name": self.local_name,
                "unconfirmed_mbid": self.unconfirmed_mbid}

    def record_automatic_outcome(self, **kwargs):
        self.recorded.append(kwargs)
        return {"protected": False}

    def settle_album_credit_match(self, **kwargs):
        self.settled.append(kwargs)
        return True


class Client:
    def __init__(self, answer):
        self.answer, self.lookups = answer, []

    def lookup_artist(self, mbid):
        self.lookups.append(mbid)
        return self.answer


def _processor(repository, client):
    return MusicBrainzArtistEnrichmentProcessor(repository=repository, client=client,
                                                resolve_artist=lambda *a, **k: {}, now=lambda: NOW)


@pytest.mark.parametrize(("local_name", "artist", "promoted"), [
    # A collaboration's credit is split per participant (S2), never given to one of them.
    ("Amberline & Cedar Quay", {"canonical_name": "Amberline"}, False),
    ("Amberline feat. Cedar Quay", {"canonical_name": "Amberline"}, False),
    ("Amberline and Cedar Quay", {"canonical_name": "Amberline"}, False),
    # A slash spelling variant of one name is that artist.
    ("Sorano/Soranō", {"canonical_name": "Soranō", "aliases": [{"name": "Sorano"}]}, True),
    ("QXV/QXV", {"canonical_name": "QXV"}, True),
    # MusicBrainz's own duo artist, credited for the albums, is the local collaboration.
    ("Tam Hollis & Corin Varga", {"canonical_name": "Varga & Hollis"}, True),
    ("Peter Andrel & Lena Morrow", {"canonical_name": "Andrel/Morrow"}, True),
    ("Owen Talley & Graham Pike", {"canonical_name": "Talley/Pike"}, True),
    # Only one member credited: never matched to that member.
    ("Ellis Brandt & Ray Calloway", {"canonical_name": "Ellis Brandt"}, False),
    # A sort name ("Thorne, Adam") is one artist's, never a duo.
    ("Adam Thorne & Julian Thorne", {"canonical_name": "Adam Thorne", "sort_name": "Thorne, Adam",
                                     "aliases": [{"name": "Thorne, Adam"}]}, False),
    ("Glasshound feat Martin Bell", {"canonical_name": "Glasshound"}, False),
    ("Tam Hollis & Corin Varga", {"canonical_name": "Varga & Smith"}, False),
    # A credited duo named as the local artist is that artist.
    ("Amberline & Cedar Quay", {"canonical_name": "Amberline & Cedar Quay"}, True),
    # A name inside the other: the album stage already proved each release is this artist's.
    ("Amberline", {"canonical_name": "Amberline Ensemble"}, True),
    # A credit unrelated to the local name never makes an artist's match.
    ("Amberline", {"canonical_name": "Ambreline Ensemble"}, False),
])
def test_a_local_collaboration_is_never_matched_to_one_participant(local_name, artist, promoted):
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, AMBERLINE)]), local_name=local_name)
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, **artist}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is promoted
    assert bool(repository.recorded) is promoted


@pytest.mark.parametrize("local_name", ["Unknown Artist", "[unknown]", ""])
def test_a_placeholder_artist_is_never_matched_from_its_albums_credits(local_name):
    """The albums of an "Unknown Artist" each get their own release's artist (Edits Queue proposes it
    per album); the placeholder artist itself is never matched."""
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, AMBERLINE)]), local_name=local_name)
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False
    assert client.lookups == [] and repository.recorded == []


def test_a_match_the_owner_undid_is_not_asked_about_or_made_again():
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, AMBERLINE)]), undone_mbid=AMBER)
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False
    assert client.lookups == [] and repository.recorded == []


def test_a_credited_artist_is_stored_through_the_artist_match_with_its_albums_as_evidence():
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, AMBERLINE)]))
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is True

    assert client.lookups == [AMBER]
    [recorded] = repository.recorded
    assert recorded["local_artist_id"] == 7 and recorded["state"] == "matched"
    assert recorded["artist"]["mbid"] == AMBER and recorded["observed_at"] == NOW
    assert [album["local_album_id"] for album in recorded["album_evidence"]] == [1, 2]
    assert "credit" in recorded["evidence_summary"]


@pytest.mark.parametrize("answer", [
    {"classification": "rate_limited"},
    {"classification": "not_found", "artist": None},
    # A merged artist answers under another MBID: not the credited artist.
    {"classification": "matched", "artist": {"mbid": OTHER, "canonical_name": "Other"}},
])
def test_an_unanswered_or_merged_lookup_stores_nothing(answer):
    repository = Repository((None, [_album(1, AMBERLINE)]))

    assert _processor(repository, Client(answer)).match_from_album_credits(local_artist_id=7) is False
    assert repository.recorded == []


def test_without_agreeing_credits_nothing_is_looked_up():
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, (OTHER, "Other"))]))
    client = Client({"classification": "matched", "artist": {"mbid": AMBER}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False
    assert client.lookups == [] and repository.recorded == []


class Artists:
    def __init__(self, calls, matched):
        self.calls, self.matched = calls, matched

    def process_next(self, *, worker_id):
        self.calls.append("artist")
        return {"processed": False, "state": "idle"}

    def match_from_album_credits(self, *, local_artist_id):
        self.calls.append(("credits", local_artist_id))
        return self.matched


class Albums:
    def __init__(self, calls, result):
        self.calls, self.result = calls, result

    def process_next(self, *, worker_id, min_priority=None):
        self.calls.append("album")
        return self.result

    def queue_artist(self, local_artist_id):
        self.calls.append(("queue", local_artist_id))


@pytest.mark.parametrize("matched, expected", [
    (True, ["artist", "album", ("credits", 7), ("queue", 7)]),
    (False, ["artist", "album", ("credits", 7)]),
])
def test_after_an_artists_albums_are_compared_its_credits_may_match_it_and_compare_them_again(matched, expected):
    calls = []
    chain = MusicBrainzEnrichmentChain(
        Artists(calls, matched), Albums(calls, {"processed": True, "state": "succeeded", "local_artist_id": 7}))

    chain.process_next(worker_id="w")

    assert calls == expected


def test_a_failed_album_job_matches_nothing():
    calls = []
    chain = MusicBrainzEnrichmentChain(
        Artists(calls, True), Albums(calls, {"processed": True, "state": "retry_wait", "local_artist_id": 7}))

    chain.process_next(worker_id="w")

    assert calls == ["artist", "album"]


@pytest.mark.parametrize(("artist", "status"), [
    # Credited under the local artist's own name, the match is the matcher's alone.
    ({"canonical_name": "Amberline"}, "auto"),
    ({"canonical_name": "AMBERLINE!"}, "auto"),
    ({"canonical_name": "Amberlijn", "aliases": [{"name": "Amberline"}]}, "auto"),
    # Another name stays to confirm in Problematic Files.
    ({"canonical_name": "Amberline Ensemble"}, "unconfirmed"),
    ({"canonical_name": "Amberlien"}, "unconfirmed"),
])
def test_a_credited_artist_named_as_the_local_artist_is_matched_without_review(artist, status):
    repository = Repository((_automatic("manual_review"), [_album(1, AMBERLINE), _album(2, AMBERLINE)]))
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, **artist}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is True

    [recorded] = repository.recorded
    assert recorded["album_credit_status"] == status
    assert ("under this name" in recorded["evidence_summary"]) is (status == "auto")


def test_a_duo_credit_is_never_the_same_name_as_one_of_its_members():
    repository = Repository((None, [_album(1, AMBERLINE)]), local_name="Amberline & Cedar Quay")
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False
    assert repository.recorded == []


@pytest.mark.parametrize(("canonical_name", "settled"), [("Amberline", True), ("Ambreline Ensemble", False)])
def test_an_unconfirmed_match_credited_under_the_artists_own_name_leaves_review(canonical_name, settled):
    """A match the album credits made before the same-name rule: kept, and no longer to confirm
    when its artist carries the local name; nothing is compared again (the match is unchanged)."""
    repository = Repository((_automatic("matched"), [_album(1, AMBERLINE)]), unconfirmed_mbid=AMBER)
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": canonical_name}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False

    assert repository.recorded == [] and client.lookups == [AMBER]
    assert [(item["local_artist_id"], item["artist_mbid"]) for item in repository.settled] == (
        [(7, AMBER)] if settled else [])


@pytest.mark.parametrize("local_name", ["Soundtrack", "OST", "Original Soundtrack", "Various", "VA",
                                        "Unknown", "Саундтрек", "Сборник"])
def test_a_generic_artist_name_is_corrected_album_by_album_and_never_matched_as_an_artist(local_name):
    """A generic tag stands for many artists; each album keeps its own release's
    credit (Edits Queue, per album) and the tag's artist is never matched library-wide."""
    repository = Repository((None, [_album(1, AMBERLINE), _album(2, AMBERLINE)]), local_name=local_name)
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": local_name}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False
    assert client.lookups == [] and repository.recorded == []


@pytest.mark.parametrize("local_name", ["Cast", "Score", "The Soundtrack of Our Lives", "Various Cruelties"])
def test_a_band_whose_name_holds_a_generic_word_is_an_artist(local_name):
    assert is_generic_artist(local_name) is False


@pytest.mark.parametrize(("albums", "promoted"), [
    # One song (one title, one length) proves no artist.
    ([_album(1, AMBERLINE, songs=1)], False),
    ([_album(1, AMBERLINE, songs=1), _album(2, AMBERLINE, songs=1)], False),
    ([_album(1, AMBERLINE, songs=0)], False),
    # One album with two songs or more is evidence; its singles agree with it.
    ([_album(1, AMBERLINE, songs=1), _album(2, AMBERLINE, songs=2)], True),
])
def test_one_song_evidence_never_matches_an_artist(albums, promoted):
    repository = Repository((None, albums))
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is promoted
    assert bool(repository.recorded) is promoted


CEDAR = "00000000-0000-4000-8000-0000000000a3"
QUAY = (OTHER, "Cedar Quay")


@pytest.mark.parametrize("local_name", ["Amberline & Cedar Quay", "Amberline and Cedar Quay", "Amberline/Cedar Quay",
                                        "Amberline, Cedar Quay", "Amberline feat. Cedar Quay", "Amberline with Cedar Quay",
                                        "Amberline vs. Cedar Quay", "Amberline; Cedar Quay", "Cedar Quay & AMBERLINE"])
def test_a_collaboration_its_albums_credit_part_by_part_is_settled_as_that_credit(local_name):
    """Every credited artist is a part of the local name and every part is credited."""
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    settled = collaboration_credit(local_name, None, [_album(1, AMBERLINE, QUAY), _album(2, QUAY, AMBERLINE)])

    assert [part["artist_mbid"] for part in settled["credit"]] == [AMBER, OTHER]
    assert [part["name"] for part in settled["credit"]] == ["Amberline", "Cedar Quay"]
    assert [album["local_album_id"] for album in settled["album_evidence"]] == [1, 2]


@pytest.mark.parametrize(("local_name", "albums", "reason"), [
    # A part of the name nobody is credited as, or a credited artist the name lacks: to review.
    ("Amberline & Cedar Quay & Friends", [_album(1, AMBERLINE, QUAY)], "names_differ"),
    ("Amberline & Cedar Quay", [_album(1, AMBERLINE, QUAY, (CEDAR, "Guest"))], "names_differ"),
    ("Amberline & Robin Example", [_album(1, AMBERLINE, QUAY)], "names_differ"),
    # The albums credit different sets of artists.
    ("Amberline & Cedar Quay", [_album(1, AMBERLINE, QUAY), _album(2, AMBERLINE)], "credits_differ"),
    # One song proves no one; one artist is H's rule, not a collaboration.
    ("Amberline & Cedar Quay", [_album(1, AMBERLINE, QUAY, songs=1)], "one_song"),
    ("Amberline & Cedar Quay", [_album(1, AMBERLINE)], "one_artist"),
    ("Amberline", [_album(1, AMBERLINE, QUAY)], "not_a_collaboration"),
    ("Amberline & Cedar Quay", [_album(1, (VARIOUS_ARTISTS_MBID, "Various Artists"), QUAY)], "credits_differ"),
    ("Amberline & Cedar Quay", [_album(1)], "no_evidence"),
])
def test_a_collaboration_whose_credit_does_not_name_it_part_by_part_is_left_for_review(local_name, albums, reason):
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    assert collaboration_credit(local_name, None, albums) == {"reason": reason}


def test_an_owners_or_confident_match_leaves_a_collaboration_alone():
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    for match in (_automatic("matched"), {"state": "manual_review", "decision_source": "manual"}):
        assert collaboration_credit("Amberline & Cedar Quay", match, [_album(1, AMBERLINE, QUAY)]) == {
            "reason": "not_open"}


def test_a_collaboration_its_albums_credit_part_by_part_is_stored_as_that_credit_without_review():
    repository = Repository((_automatic("ambiguous"), [_album(1, AMBERLINE, QUAY), _album(2, AMBERLINE, QUAY)]),
                            local_name="Amberline & Cedar Quay")
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, "canonical_name": "Amberline"}})

    # Nothing about the albums changes, so they are not compared again.
    assert _processor(repository, client).match_from_album_credits(local_artist_id=7) is False

    [recorded] = repository.recorded
    assert client.lookups == [] and recorded["state"] == "collaboration" and recorded["artist"] is None
    assert [part["artist_mbid"] for part in recorded["collaboration"]] == [AMBER, OTHER]
    assert [album["local_album_id"] for album in recorded["album_evidence"]] == [1, 2]
    assert "album_credit_status" not in recorded


@pytest.mark.parametrize(("local_name", "albums"), [
    ("Amberline & Cedar Quay & Friends", [_album(1, AMBERLINE, QUAY)]),
    ("Amberline & Cedar Quay", [_album(1, AMBERLINE, QUAY, songs=1)]),
])
def test_a_collaboration_not_named_part_by_part_is_left_for_review(local_name, albums):
    repository = Repository((_automatic("ambiguous"), albums), local_name=local_name)

    assert _processor(repository, Client({})).match_from_album_credits(local_artist_id=7) is False
    assert repository.recorded == []


def _people(*parts):
    """Credited artists: (MBID, credited name) or (MBID, credited name, sort name, aliases)."""
    album = _album(1, *[(part[0], part[1]) for part in parts])
    for credit, part in zip(album["credits"], parts):
        if len(part) > 2:
            credit["sort_name"], credit["aliases"] = part[2], list(part[3])
    return album


ADA, BEN = "00000000-0000-4000-8000-0000000000b1", "00000000-0000-4000-8000-0000000000b2"


@pytest.mark.parametrize(("local_name", "parts"), [
    # A part may be a credited artist's surname...
    ("North & South", [(ADA, "Ada North"), (BEN, "Ben South")]),
    ("North and Ben South", [(ADA, "Ada North"), (BEN, "Ben South")]),
    # ...the surname of its sort name...
    ("Nordh & South", [(ADA, "Ada N.", "Nordh, Ada", []), (BEN, "Ben South")]),
    # ...one of its MusicBrainz aliases...
    ("Ada of the North & Ben South", [(ADA, "Ada North", "North, Ada", ["Ada of the North"]), (BEN, "Ben South")]),
    # ...or its name written without spaces.
    ("AdaNorth & Ben South", [(ADA, "Ada North"), (BEN, "Ben South")]),
    # Two surnames without a join between them name the two credited artists.
    ("North South", [(ADA, "Ada North"), (BEN, "Ben South")]),
])
def test_a_collaboration_named_by_surnames_aliases_or_fused_names_is_settled(local_name, parts):
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    settled = collaboration_credit(local_name, None, [_people(*parts)])

    assert [part["artist_mbid"] for part in settled["credit"]] == [ADA, BEN]


@pytest.mark.parametrize(("local_name", "reason"), [
    ("North & South & Friends", "names_differ"),  # a part nobody is credited as
    ("North & West", "names_differ"),
    ("Ada South", "names_differ"),  # a first name is not a surname
    ("North", "not_a_collaboration"),
])
def test_a_surname_or_word_that_names_no_credited_artist_stays_for_review(local_name, reason):
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    assert collaboration_credit(local_name, None, [_people((ADA, "Ada North"), (BEN, "Ben South"))]) == {
        "reason": reason}


def test_two_parts_with_one_name_settle_two_credited_artists_of_that_name():
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    settled = collaboration_credit("North with North", None, [_people((ADA, "North"), (BEN, "North"))])

    assert [part["artist_mbid"] for part in settled["credit"]] == [ADA, BEN]


@pytest.mark.parametrize(("seconds", "reason"), [(599, "one_song"), (601, None)])
def test_a_long_single_track_album_is_more_than_one_song(seconds, reason):
    """One track over ten minutes is an album, not a single song."""
    from music_app.services.musicbrainz_album_credit_match import collaboration_credit

    album = {**_album(1, AMBERLINE, QUAY, songs=1), "longest_track_seconds": seconds}
    settled = collaboration_credit("Amberline & Cedar Quay", None, [album])

    assert settled.get("reason") == reason
    assert (credited_artist(None, [{**_album(1, AMBERLINE, songs=1), "longest_track_seconds": seconds}]) is None) is bool(reason)


# Artist matcher 6: certain albums settle an artist under another spelling ---------------------------------

def _whole(album_id, *credits):
    return {**_album(album_id, *credits), "whole": True}


def _settle(local_name, artist, albums, elsewhere=()):
    repository = Repository((_automatic("manual_review"), list(albums)), local_name=local_name)
    loaded = repository.load_album_credit_evidence
    repository.load_album_credit_evidence = lambda **kwargs: {**loaded(**kwargs), "elsewhere": list(elsewhere)}
    client = Client({"classification": "matched", "artist": {"mbid": AMBER, **artist}})
    _processor(repository, client).match_from_album_credits(local_artist_id=7)
    return repository.recorded


def test_another_spelling_is_settled_when_every_album_is_certain_and_waits_when_one_is_not():
    typo = {"canonical_name": "Amberlien"}
    [settled] = _settle("Amberline", typo, [_whole(1, AMBERLINE), _whole(2, AMBERLINE)])
    assert settled["album_credit_status"] == "auto"
    [waiting] = _settle("Amberline", typo, [_whole(1, AMBERLINE), _album(2, AMBERLINE)])
    assert waiting["album_credit_status"] == "unconfirmed"


def test_certain_albums_credited_under_another_spelling_settle_an_artist_no_album_credit_names():
    [settled] = _settle("Amberline", {"canonical_name": "Amberlien"}, [],
                        elsewhere=[_whole(1, AMBERLINE), _whole(2, AMBERLINE)])
    assert settled["album_credit_status"] == "auto"
    assert [album["local_album_id"] for album in settled["album_evidence"]] == [1, 2]


@pytest.mark.parametrize(("local_name", "artist"), [
    ("Norway", {"canonical_name": "Amberline"}),  # a wrong tag names no artist
    ("Cedar Quay Quartet", {"canonical_name": "Amberline"}),  # performers against the credited composer
    ("Amberline & Cedar Quay", {"canonical_name": "Amberline"}),  # a joint tag against one of its parts
    ("Soundtrack", {"canonical_name": "Amberline"}),
    ("Various Artists", {"canonical_name": "Amberline"}),
])
def test_an_unrelated_joint_or_generic_tag_is_never_settled_by_its_albums_however_certain(local_name, artist):
    assert _settle(local_name, artist, [], elsewhere=[_whole(1, AMBERLINE), _whole(2, AMBERLINE)]) == []


def test_a_certain_album_credited_to_an_unrelated_name_is_no_evidence_and_asks_nothing():
    from music_app.services.musicbrainz_album_credit_match import evidence_albums

    def evidence(*elsewhere, albums=()):
        return evidence_albums({"local_name": "Amberline", "albums": list(albums), "elsewhere": list(elsewhere)})

    stranger = _whole(1, (OTHER, "Cedar Quay"))
    assert evidence(stranger) == []
    assert evidence(_whole(2, (AMBER, "Amberlien")), stranger) == [], "one stranger leaves the artist open"
    [spelled] = evidence(_whole(2, (AMBER, "Amberlien")))
    assert spelled["local_album_id"] == 2
    renamed = _people((AMBER, "Cedar Quay", "Cedar Quay", ["Amberline"]))
    assert evidence(renamed) == [renamed], "a stored alias is the artist's own name"
    named = _album(3, AMBERLINE)
    assert evidence(stranger, albums=[named]) == [named]


def test_albums_whose_credit_names_the_artist_are_not_outvoted_by_one_credited_elsewhere():
    [settled] = _settle("Amberline", {"canonical_name": "Amberline"}, [_album(1, AMBERLINE), _album(2, AMBERLINE)],
                        elsewhere=[_whole(3, (OTHER, "Cedar Quay"))])
    assert [album["local_album_id"] for album in settled["album_evidence"]] == [1, 2]


def test_certain_albums_credited_to_two_artists_or_of_one_song_settle_nothing():
    assert _settle("Amberline", {"canonical_name": "Amberlien"}, [],
                   elsewhere=[_whole(1, AMBERLINE), _whole(2, (OTHER, "Amberlien"))]) == []
    one_song = {**_whole(1, AMBERLINE), "songs": 1}
    assert _settle("Amberline", {"canonical_name": "Amberlien"}, [], elsewhere=[one_song]) == []
