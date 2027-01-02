"""The covers of Home's albums are found and stored before anyone opens it (music_app/services/release_covers.py)."""
from types import SimpleNamespace

from music_app.services import release_covers
from music_app.services.release_met_albums import Lookup


class _Catalog:
    """The stored pictures, and the met albums that are due."""
    def __init__(self, pictures=(), shops=(), due=(), reviewed=()):
        self.reviewed, self.shown = list(reviewed), []
        self.pictures, self.shops, self.waiting = [{"others": [], "untried": True, **row} for row in pictures], list(shops), list(due)
        self.joined = 0
        self.asked, self.stored, self.shop_stored, self.found = [], [], [], []
        self.listening, self.heard = [], []

    def pictures_to_store(self, limit): self.asked.append(limit); return self.pictures[:limit]
    def source_pictures_to_try(self, limit): return self.reviewed[:limit]
    def save_source_picture(self, release_id, url): self.shown.append((release_id, url))
    def shop_pictures_to_store(self, limit): self.asked.append(limit); return self.shops[:limit]
    def hide_doubles(self): self.joined += 1
    def due(self, limit): self.asked.append(limit); return self.waiting[:limit]
    def save_picture_stored(self, release_id, *, stored, other_url=""): self.stored.append((release_id, stored, other_url))
    def save_shop_picture_stored(self, link_id, *, stored): self.shop_stored.append((link_id, stored))
    def remember_lookup(self, release_id, lookup): self.found.append((release_id, lookup))
    def listen_links_due(self, limit): return self.listening[:limit]
    def save_listen_links(self, release_id, album, songs, *, ask_again): self.heard.append((release_id, album, songs, ask_again))


def _run(catalog, *, answers, other="", lookup=Lookup(asked_facts=True)):
    """One round where only the addresses in `answers` give a picture and the regular search finds `other`."""
    names = {"remote_cover_card_preview": lambda url, **_kwargs: (b"picture" if url in answers else None, "image/jpeg"),
             "find_covers": lambda artist, title, *, fetch, search: [{"url": other}] if other else [],
             "look_up_album": lambda _config, _album, *, fetch, search, choose: lookup}
    kept = {name: getattr(release_covers, name) for name in names}
    for name, value in names.items():
        setattr(release_covers, name, value)
    try:
        return release_covers.store_release_covers({"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"}, catalog, catalog)
    finally:
        for name, value in kept.items():
            setattr(release_covers, name, value)


def test_a_round_stores_the_albums_and_the_shops_pictures_and_looks_up_a_new_album():
    album = {"id": 1, "artist": "Gypsum Quay", "title": "Salt", "url": "https://a.example/1.jpg"}
    catalog = _Catalog([album], [{"id": 9, "url": "https://shop.example/9.jpg"}],
                       [{"id": 2}])
    worked = _run(catalog, answers={"https://a.example/1.jpg"}, other="https://b.example/2.jpg")
    assert worked == 3
    assert catalog.stored == [(1, True, "")]
    assert catalog.shop_stored == [(9, False)]
    assert catalog.found == [(2, Lookup(asked_facts=True))] and catalog.joined == 1


def test_a_picture_whose_site_does_not_answer_is_taken_from_another_that_does():
    album = {"id": 1, "artist": "Gypsum Quay", "title": "Salt", "url": "https://down.example/1.jpg"}
    catalog = _Catalog([album])
    _run(catalog, answers={"https://b.example/1.jpg"}, other="https://b.example/1.jpg")
    assert catalog.stored == [(1, True, "https://b.example/1.jpg")]
    catalog = _Catalog([album])
    _run(catalog, answers=set(), other="https://b.example/1.jpg")
    assert catalog.stored == [(1, False, "")]
    # A cover found earlier is taken before anything is searched for, and the search is made only once.
    catalog = _Catalog([{**album, "others": ["https://c.example/1.jpg"]}, {**album, "id": 2, "untried": False}])
    _run(catalog, answers={"https://b.example/1.jpg", "https://c.example/1.jpg"}, other="https://b.example/1.jpg")
    assert sorted(catalog.stored) == [(1, True, "https://c.example/1.jpg"), (2, False, "")]


def test_a_round_in_which_no_database_answers_does_not_call_the_next_one_at_once():
    assert _run(_Catalog(due=[{"id": n} for n in range(9)]), answers=set(), lookup=Lookup(asked_facts=True, busy=True)) == 0


def test_a_round_is_bounded_however_many_albums_wait():
    albums = [{"id": n, "artist": "A", "title": str(n), "url": f"https://a.example/{n}"} for n in range(1000)]
    catalog = _Catalog(albums, albums, albums)
    _run(catalog, answers=set())
    assert len(catalog.stored) == len(catalog.shop_stored) == release_covers.PICTURES_PER_ROUND
    assert catalog.found == []  # known pictures come before the slow lookups
    catalog = _Catalog([], [], albums)
    _run(catalog, answers=set())
    assert len(catalog.found) == release_covers.LOOKUPS_PER_ROUND and catalog.joined == 0, "more albums follow"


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


def test_a_reviewed_album_shows_its_reviews_picture_at_once(monkeypatch):
    """Owner (2027-01-01): three albums of one article stood without covers although the article shows them."""
    monkeypatch.setattr(release_covers, "fetch_remote_cover_bytes", lambda url, *, user_agent: (url.encode(), "image/jpeg"))
    monkeypatch.setattr(release_covers, "is_good_cover", lambda payload: b"banner" not in payload)
    reviewed = [{"id": 1, "pictures": ["https://mind.example/banner.jpg", "https://mind.example/1.jpg"]},
                {"id": 2, "pictures": ["http://mind.example/2.jpg", "https://mind.example/banner.jpg"]}]
    catalog = _Catalog(reviewed=reviewed)
    assert _run(catalog, answers={"https://mind.example/1.jpg", "https://mind.example/banner.jpg"}) == 2
    assert sorted(catalog.shown) == [(1, "https://mind.example/1.jpg"), (2, "")], "tried once, and no banner stands as a cover"


def test_an_album_reviewed_by_a_site_kept_from_claude_is_never_put_to_claude(monkeypatch):
    asked = {}

    class _Reviewed(_Catalog):
        def albums_reviewed_by(self, sources, album_ids):
            assert "feed:The Guardian Album Reviews" in sources and list(album_ids) == [2, 3]
            return {3}

    def look_up(_config, album, *, fetch, search, choose):
        choose(album)
        return Lookup(asked_facts=True)

    def loosely_found(album, *, read, client):
        asked[album["id"]] = client
        return "", ""

    monkeypatch.setattr(release_covers, "estimates_client", lambda key: "claude")
    monkeypatch.setattr(release_covers, "look_up_album", look_up)
    monkeypatch.setattr(release_covers, "loosely_found_cover", loosely_found)
    catalog = _Reviewed(due=[{"id": 2, "needs_cover": True}, {"id": 3, "needs_cover": True}])
    release_covers.store_release_covers(
        {"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test", "ALBUM_HAVEN_ANTHROPIC_API_KEY": "key"}, catalog, catalog)
    assert asked == {2: "claude", 3: None}


def test_a_batch_finds_where_albums_can_be_listened_to_and_the_next_batch_waits(monkeypatch):
    monkeypatch.setattr(release_covers, "_LISTEN_BATCH_AT", [float("-inf")])
    monkeypatch.setattr(release_covers, "album_links", lambda album, *, read, musicbrainz: (
        {"deezer": "https://www.deezer.com/album/3"} if album["id"] == 1 else {}))
    monkeypatch.setattr(release_covers, "song_links", lambda artist, titles, *, read: (
        {titles[0]: {"apple": "https://music.apple.com/us/album/a/8?i=9"}} if titles else {}))
    today = release_covers.date.today()
    catalog = _Catalog()
    catalog.listening = [
        {"id": 1, "artist": "Northlight", "title": "Low Water", "release_date": today, "tracks": [{"title": "First Light"}]},
        {"id": 2, "artist": "Northlight", "title": "Next", "release_date": today + release_covers.timedelta(days=30), "tracks": [{"title": "Single"}]},
        {"id": 3, "artist": "Northlight", "title": "Old", "release_date": today - release_covers.timedelta(days=400), "tracks": None},
    ]
    config = {"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"}
    assert release_covers.store_release_covers(config, catalog, catalog) == 0, "a batch of these calls no next round at once"
    assert sorted(catalog.heard, key=lambda row: row[0]) == [
        (1, {"deezer": "https://www.deezer.com/album/3"}, {}, True),
        (2, {}, {"Single": {"apple": "https://music.apple.com/us/album/a/8?i=9"}}, True),
        (3, {}, {}, False),
    ]
    # Within the minute the services are left alone.
    catalog.heard.clear()
    release_covers.store_release_covers(config, catalog, catalog)
    assert catalog.heard == []


def test_a_service_that_does_not_answer_leaves_the_album_to_be_asked_about_again(monkeypatch):
    monkeypatch.setattr(release_covers, "_LISTEN_BATCH_AT", [float("-inf")])

    def busy(album, *, read, musicbrainz):
        raise TimeoutError
    monkeypatch.setattr(release_covers, "album_links", busy)
    catalog = _Catalog()
    catalog.listening = [{"id": 1, "artist": "Northlight", "title": "Low Water", "release_date": None, "tracks": []}]
    assert release_covers.store_release_covers({"MUSICBRAINZ_USER_AGENT": "AlbumHaven/test"}, catalog, catalog) == 0
    assert catalog.heard == []
