"""For an artist MusicBrainz knows, every album none of its own release groups is titled like is searched by
title and artist name in the release-group index (matcher 11), not only the few the slower credit searches
reach per job. Hand-built mirror; nothing calls MusicBrainz."""
from __future__ import annotations

from music_app.services import musicbrainz_release_identity as identity


def test_every_untitled_album_of_a_known_artist_gets_the_title_and_artist_search(monkeypatch):
    searched = []

    def by_title_and_artist(album, local_name, mirror, related):
        searched.append(album["title"])
        return None

    monkeypatch.setattr(identity, "_release_by_title_and_artist", by_title_and_artist)
    monkeypatch.setattr(identity, "_credited_release",
                        lambda album, local_name, mirror, related=None: (identity._unresolved(album, "no_title_match"), None))
    albums = [{"id": number, "title": f"Vela {number}", "tracks": []} for number in range(1, 8)]
    results = [identity._unresolved(album, "no_title_match") for album in albums]
    identity._search_unmatched_titles(albums, results, "Lantern Collective", mirror=None)
    assert searched == [album["title"] for album in albums]


def test_an_album_the_budget_never_reached_is_asked_again(monkeypatch):
    calls = []

    def by_title_and_artist(album, local_name, mirror, related):
        calls.append(album["title"])
        return identity._unresolved(album, "budget_exhausted"), None

    monkeypatch.setattr(identity, "_release_by_title_and_artist", by_title_and_artist)
    albums = [{"id": number, "title": f"Vela {number}", "tracks": []} for number in range(1, 4)]
    results = [identity._unresolved(album, "no_title_match") for album in albums]
    assert identity._search_unmatched_titles(albums, results, "Lantern Collective", mirror=None) == {}
    assert calls == ["Vela 1"]
    assert [result["diagnostic"] for result in results] == ["budget_exhausted", "no_title_match", "no_title_match"]
