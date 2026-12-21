"""One artist's job spends its request budget on new questions: a request it already asked is answered from
that job's own copy (matcher 12). Shaped on artist 555780, whose albums are six editions of one release
group; names invented."""
from __future__ import annotations

from music_app.services.musicbrainz_enrichment import _Mirror


class _Client:
    def __init__(self):
        self.requests = []

    def get_json(self, url, user_agent, **_kwargs):
        self.requests.append(url)
        return {"classification": "complete", "tracks": [{"title": "Harbour Lights"}]}

    def release_group_tracks(self, group_id, **_kwargs):
        return self.get_json(f"http://mirror/release-group/{group_id}", "Test")


def test_artist_555780_a_request_asked_again_in_one_job_spends_no_budget_and_answers_a_fresh_copy():
    client = _Client()
    mirror = _Mirror(client, 5)
    first = mirror.call("release_group_tracks", "group-1")
    first["tracks"].append({"title": "changed by its caller"})
    again = mirror.call("release_group_tracks", "group-1")
    assert again["tracks"] == [{"title": "Harbour Lights"}]
    assert (mirror.remaining, len(client.requests)) == (4, 1)


def test_artist_555780_negative_a_new_request_or_another_job_asks_again():
    client = _Client()
    mirror = _Mirror(client, 5)
    mirror.call("release_group_tracks", "group-1")
    mirror.call("release_group_tracks", "group-2")
    _Mirror(client, 5).call("release_group_tracks", "group-1")
    assert len(client.requests) == 3 and mirror.remaining == 3
