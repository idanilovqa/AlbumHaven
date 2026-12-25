from __future__ import annotations

from datetime import datetime, timezone

import pytest

from music_app.services.musicbrainz_enrichment_api import (
    MusicBrainzEnrichmentApiService,
    MusicBrainzProviderUnavailable,
    build_musicbrainz_enrichment_api_service,
)


NOW = datetime(2026, 11, 4, 12, 0, tzinfo=timezone.utc)
MBID = "b0fe8ef0-d59b-4d41-afee-2d21b59112ab"


class FakeRepository:
    def __init__(self, *, problem=True):
        self.problem = problem
        self.calls = []

    def get_artist_problem(self, *, local_artist_id):
        self.calls.append(("get", local_artist_id))
        return {"local_artist_id": local_artist_id, "candidates": []} if self.problem else None

    def assign_manual_match(self, **kwargs):
        self.calls.append(("assign", kwargs))
        return True

    def enqueue_artist(self, **kwargs):
        self.calls.append(("enqueue", kwargs))
        return {"enqueued": True}

    def request_artist_sync(self, **kwargs):
        self.calls.append(("sync", kwargs))
        return {"enqueued_count": 0, "completed": False}


class FakeClient:
    def __init__(self, classification="matched"):
        self.classification = classification
        self.lookups = []

    def lookup_artist(self, mbid):
        self.lookups.append(mbid)
        if self.classification != "matched":
            return {"classification": self.classification, "artist": None}
        return {"classification": "matched", "artist": {
            "mbid": MBID, "canonical_name": "Angra", "preferred_native_name": None,
            "country_code": "BR", "artist_type": "Group",
        }}


class FakeAlbums:
    def __init__(self, error=None):
        self.error = error
        self.queued = []

    def enqueue(self, **kwargs):
        self.queued.append(kwargs)
        if self.error:
            raise self.error
        return 1


def service(repository=None, client=None, albums=None):
    return MusicBrainzEnrichmentApiService(
        repository or FakeRepository(), client or FakeClient(), now=lambda: NOW, albums=albums,
    )


def test_validation_accepts_a_url_and_returns_a_safe_verified_candidate():
    client = FakeClient()

    candidate = service(client=client).validate_manual_artist(
        local_artist_id=7, artist_reference=f"https://musicbrainz.org/artist/{MBID}",
    )

    assert client.lookups == [MBID]
    assert candidate["artist_mbid"] == MBID
    assert candidate["musicbrainz_url"] == f"https://musicbrainz.org/artist/{MBID}"
    assert candidate["country"] == "BR"


def test_validation_rejects_wrong_entities_and_unknown_artists():
    assert service(client=FakeClient("not_found")).validate_manual_artist(
        local_artist_id=7, artist_reference=MBID,
    ) is None
    assert service(repository=FakeRepository(problem=False)).validate_manual_artist(
        local_artist_id=7, artist_reference=MBID,
    ) is None


@pytest.mark.parametrize("classification", ["provider_unavailable", "rate_limited", "catch_up_pending"])
def test_provider_failures_surface_as_unavailable_instead_of_not_found(classification):
    with pytest.raises(MusicBrainzProviderUnavailable):
        service(client=FakeClient(classification)).validate_manual_artist(
            local_artist_id=7, artist_reference=MBID,
        )


def test_assignment_verifies_with_the_provider_before_the_write():
    repository = FakeRepository()
    client = FakeClient()

    result = service(repository, client).assign_manual_match(
        local_artist_id=7, actor_account_id=3, artist_mbid=MBID,
        evidence_summary="Owner selected Angra.", request_ref="req-1",
    )

    assert result == {"assigned": True}
    assert client.lookups == [MBID]
    [(kind, kwargs)] = [call for call in repository.calls if call[0] == "assign"]
    assert kwargs["artist"]["mbid"] == MBID
    assert kwargs["actor_account_id"] == 3
    assert kwargs["observed_at"] == NOW


def test_assignment_of_an_unverified_identifier_never_writes():
    repository = FakeRepository()

    result = service(repository, FakeClient("not_found")).assign_manual_match(
        local_artist_id=7, actor_account_id=3, artist_mbid=MBID,
        evidence_summary="Owner selected Angra.", request_ref="req-1",
    )

    assert result == {"assigned": False}
    assert not [call for call in repository.calls if call[0] == "assign"]


def test_an_assigned_artists_albums_are_compared_again_at_once():
    albums = FakeAlbums()

    result = service(albums=albums).assign_manual_match(
        local_artist_id=7, actor_account_id=3, artist_mbid=MBID,
        evidence_summary="Selected by hand.", request_ref="req-1",
    )

    assert result == {"assigned": True}
    assert albums.queued == [{"reason": "artist_identity_changed", "local_artist_id": 7, "observed_at": NOW,
                              "force": True}]


def test_a_refused_assignment_compares_no_album():
    albums, refusing = FakeAlbums(), FakeRepository()
    refusing.assign_manual_match = lambda **_kwargs: False

    for repository, client in ((refusing, FakeClient()), (FakeRepository(), FakeClient("not_found"))):
        assert service(repository, client, albums).assign_manual_match(
            local_artist_id=7, actor_account_id=3, artist_mbid=MBID,
            evidence_summary="Selected by hand.", request_ref="req-1",
        ) == {"assigned": False}

    assert albums.queued == []


def test_an_assignment_stands_when_its_album_comparison_cannot_be_queued():
    assert service(albums=FakeAlbums(RuntimeError("queue"))).assign_manual_match(
        local_artist_id=7, actor_account_id=3, artist_mbid=MBID,
        evidence_summary="Selected by hand.", request_ref="req-1",
    ) == {"assigned": True}


def test_retry_and_sync_schedule_idempotent_work():
    repository = FakeRepository()
    api = service(repository)

    assert api.enqueue_artist(local_artist_id=7, reason="authorized_retry") == {"enqueued": True}
    assert api.request_artist_sync(reason="library_menu_sync") == {"enqueued_count": 0, "completed": False}
    assert ("sync", {"reason": "library_menu_sync", "observed_at": NOW}) in repository.calls
    assert ("enqueue", {"local_artist_id": 7, "reason": "authorized_retry", "observed_at": NOW}) in repository.calls


def test_builder_uses_the_configured_mirror_and_never_negative_caches():
    api = build_musicbrainz_enrichment_api_service({
        "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://album_haven_app@localhost/album_haven_test",
        "MUSICBRAINZ_BASE_URL": "http://localhost:5050/ws/2/",
    })

    assert api._client.base_url == "http://localhost:5050/ws/2"
    assert api._client.get_json.keywords == {"cache_failures": False}


def test_review_rows_carry_the_canonical_gallery_artist_for_alias_combined_groups():
    class ReviewRepository(FakeRepository):
        def list_present_artist_review(self):
            return [
                {"local_artist_name": "Kipelov", "unresolved_reason": "MBID: Not found"},
                {"local_artist_name": "Ария", "unresolved_reason": None},
            ]

    calls = []

    def canonical(names):
        calls.append(list(names))
        return {"Kipelov": "Кипелов"}

    api = MusicBrainzEnrichmentApiService(
        ReviewRepository(), FakeClient(), gallery_artist_names=canonical, now=lambda: NOW,
    )

    rows = api.list_present_artist_review()

    assert calls == [["Kipelov", "Ария"]]
    assert [row["gallery_artist"] for row in rows] == ["Кипелов", "Ария"]


def test_canonical_gallery_artist_names_use_the_root_gallery_alias_map(monkeypatch):
    from music_app.services.library_browse_postgres import PostgresLibraryBrowseRepository

    from contextlib import nullcontext

    repository = PostgresLibraryBrowseRepository.__new__(PostgresLibraryBrowseRepository)
    # The names' aliases are read by key on a browse lease (owner, 12-04).
    monkeypatch.setattr(repository, "_browse_connection_context", lambda: nullcontext(None), raising=False)
    monkeypatch.setattr(repository, "_load_keyed_alias_maps", lambda _query="", **_kwargs: {
        "alias_to_canonical": {"Kipelov": "Кипелов", "kipelov band": "Кипелов"},
    }, raising=False)

    assert repository.canonical_gallery_artist_names(["Kipelov", "Kipelov Band", "Angra"]) == {
        "Kipelov": "Кипелов", "Kipelov Band": "Кипелов", "Angra": "Angra",
    }
