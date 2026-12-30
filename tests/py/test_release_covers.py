"""The covers of Home's albums are found and stored before anyone opens it (music_app/services/release_covers.py)."""
from types import SimpleNamespace

from music_app.services import release_covers


class _Catalog:
    def __init__(self, pictures=(), shops=(), missing=()):
        self.pictures, self.shops, self.missing = list(pictures), list(shops), list(missing)
        self.asked, self.stored, self.shop_stored, self.found = [], [], [], []

    def pictures_to_store(self, limit): self.asked.append(limit); return self.pictures[:limit]
    def shop_pictures_to_store(self, limit): self.asked.append(limit); return self.shops[:limit]
    def releases_needing_covers(self, limit): self.asked.append(limit); return self.missing[:limit]
    def save_picture_stored(self, release_id, *, stored, other_url=""): self.stored.append((release_id, stored, other_url))
    def save_shop_picture_stored(self, link_id, *, stored): self.shop_stored.append((link_id, stored))
    def save_cover(self, release_id, url): self.found.append((release_id, url))


def _run(catalog, *, answers, other=""):
    """One round where only the addresses in `answers` give a picture and the regular search finds `other`."""
    names = {"remote_cover_card_preview": lambda url, **_kwargs: (b"picture" if url in answers else None, "image/jpeg"),
             "find_cover": lambda artist, title, pictures, *, fetch, search: other}
    kept = {name: getattr(release_covers, name) for name in names}
    for name, value in names.items():
        setattr(release_covers, name, value)
    try:
        return release_covers.store_release_covers({"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"}, catalog)
    finally:
        for name, value in kept.items():
            setattr(release_covers, name, value)


def test_a_round_stores_the_albums_and_the_shops_pictures_and_looks_for_missing_covers():
    album = {"id": 1, "artist": "Gypsum Quay", "title": "Salt", "url": "https://a.example/1.jpg"}
    catalog = _Catalog([album], [{"id": 9, "url": "https://shop.example/9.jpg"}],
                       [{"id": 2, "artist": "Gypsum Quay", "title": "Lime", "pictures": []}])
    worked = _run(catalog, answers={"https://a.example/1.jpg"}, other="https://b.example/2.jpg")
    assert worked == 3
    assert catalog.stored == [(1, True, "")]
    assert catalog.shop_stored == [(9, False)]
    assert catalog.found == [(2, "https://b.example/2.jpg")]


def test_a_picture_whose_site_does_not_answer_is_taken_from_another_that_does():
    album = {"id": 1, "artist": "Gypsum Quay", "title": "Salt", "url": "https://down.example/1.jpg"}
    catalog = _Catalog([album])
    _run(catalog, answers={"https://b.example/1.jpg"}, other="https://b.example/1.jpg")
    assert catalog.stored == [(1, True, "https://b.example/1.jpg")]
    catalog = _Catalog([album])
    _run(catalog, answers=set(), other="https://b.example/1.jpg")
    assert catalog.stored == [(1, False, "")]


def test_a_round_is_bounded_however_many_albums_wait():
    albums = [{"id": n, "artist": "A", "title": str(n), "url": f"https://a.example/{n}"} for n in range(1000)]
    catalog = _Catalog(albums, albums, [{**album, "pictures": []} for album in albums])
    _run(catalog, answers=set())
    assert len(catalog.stored) == len(catalog.shop_stored) == release_covers.PICTURES_PER_ROUND
    assert catalog.found == []  # known pictures come before the slow searches
    catalog = _Catalog([], [], [{**album, "pictures": []} for album in albums])
    _run(catalog, answers=set())
    assert len(catalog.found) == release_covers.SEARCHES_PER_ROUND


def test_the_next_round_follows_at_once_while_albums_wait_and_also_after_a_failure():
    import music_app.worker as worker

    queued, kept = [], (worker.connection_factory, worker.enqueue, release_covers.store_release_covers)
    worker.connection_factory = lambda _config: (lambda: None)
    worker.enqueue = lambda _config, kind, **options: queued.append((kind, options["delay_seconds"]))
    context = SimpleNamespace(config={}, checkpoint=lambda: None)

    def broken(*_args, **_kwargs):
        raise OSError("down")

    try:
        for round_ in (lambda *_args, **_kwargs: 3, lambda *_args, **_kwargs: 0, broken):
            release_covers.store_release_covers = round_
            try:
                release_covers.run_release_covers_job(context)
            except OSError:
                pass
    finally:
        worker.connection_factory, worker.enqueue, release_covers.store_release_covers = kept
    assert queued == [("releases.covers", release_covers.NEXT_ROUND_SECONDS), ("releases.covers", release_covers.IDLE_SECONDS),
                      ("releases.covers", release_covers.IDLE_SECONDS)]


def test_a_cover_art_archive_picture_is_read_from_its_store_and_else_from_the_archives_own_address():
    """The archive's own address took 7 to 12 seconds to name the store (owner, 2026-12-30: covers load slowly)."""
    from music_app.services import cover_lookup_runtime as covers

    release, asked = "0b9a6cb4-5c1d-4d9e-8f0a-3f6f3c0a1b2c", []
    store = f"https://archive.org/download/mbid-{release}/mbid-{release}-"
    page = f"https://coverartarchive.org/release/{release}/"
    assert covers.cover_art_archive_store_url(page + "46581529324-500.jpg") == store + "46581529324_thumb500.jpg"
    assert covers.cover_art_archive_store_url(page + "46581529324.png") == store + "46581529324.png"
    assert covers.cover_art_archive_store_url("https://site.example/cover.jpg") == ""

    def fetch(answers):
        def read(url, **_kwargs):
            asked.append(url)
            return SimpleNamespace(payload=b"picture" if url in answers else None, mime_type="image/jpeg")
        return read

    kept = covers.fetch_remote_image
    try:
        for answers, expected in (({store + "7_thumb500.jpg"}, [store + "7_thumb500.jpg"]),
                                  ({page + "7-500.jpg"}, [store + "7_thumb500.jpg", page + "7-500.jpg"])):
            asked.clear()
            covers.fetch_remote_image = fetch(answers)
            assert covers.fetch_remote_cover_bytes(page + "7-500.jpg", user_agent="AlbumHaven")[0] == b"picture"
            assert asked == expected
    finally:
        covers.fetch_remote_image = kept
