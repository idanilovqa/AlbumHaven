"""Where an album can be listened to (music_app/services/release_listen_links.py)."""
from music_app.services.release_listen_links import (
    TRACKS_ASKED, album_links, apple_album, deezer_album, musicbrainz_links, service_of, song_links,
)

DEEZER = {"data": [
    {"artist": {"name": "Northlight"}, "title": "Low Water (Live)", "link": "https://www.deezer.com/album/1"},
    {"artist": {"name": "Northlights"}, "title": "Low Water", "link": "https://www.deezer.com/album/2"},
    {"artist": {"name": "NORTHLIGHT"}, "title": "Low Water", "link": "https://www.deezer.com/album/3"},
]}
APPLE = {"results": [
    {"artistName": "Northlight", "collectionName": "High Water", "collectionViewUrl": "https://music.apple.com/us/album/high-water/1?uo=4"},
    {"artistName": "Northlight", "collectionName": "Low Water - EP", "collectionViewUrl": "https://music.apple.com/us/album/low-water/2?uo=4"},
]}


def _read(answers):
    asked = []

    def read(url):
        asked.append(url)
        return next((answer for part, answer in answers.items() if part in url), None)
    return asked, read


def test_an_address_belongs_to_a_service_only_at_that_services_own_host():
    assert service_of("https://open.spotify.com/album/1") == "spotify"
    assert service_of("https://northlight.bandcamp.com/album/low-water") == "bandcamp"
    assert service_of("https://music.youtube.com/playlist?list=1") == "youtube"
    assert service_of("http://open.spotify.com/album/1") == "", "not without https"
    assert service_of("https://open.spotify.com.example.test/album/1") == ""
    assert service_of("https://example.test/?u=https://www.deezer.com/album/1") == ""


def test_musicbrainz_gives_the_albums_own_pages_one_per_service():
    release = {"relations": [
        {"url": {"resource": "https://open.spotify.com/artist/9"}},
        {"url": {"resource": "https://open.spotify.com/album/1"}},
        {"url": {"resource": "https://open.spotify.com/album/2"}},
        {"url": {"resource": "https://northlight.bandcamp.com/album/low-water"}},
        {"url": {"resource": "https://music.youtube.com/playlist?list=OLAK5"}},
        {"url": {"resource": "https://www.amazon.com/dp/B000"}},
        {"type": "discogs"},
    ]}
    assert musicbrainz_links(release) == {
        "spotify": "https://open.spotify.com/album/1", "bandcamp": "https://northlight.bandcamp.com/album/low-water",
        "youtube": "https://music.youtube.com/playlist?list=OLAK5"}
    assert musicbrainz_links(None) == {} and musicbrainz_links({}) == {}


def test_a_services_album_is_taken_only_under_the_same_name_by_the_same_artist():
    assert deezer_album("Northlight", "Low Water", _read({"deezer": DEEZER})[1]) == "https://www.deezer.com/album/3"
    assert deezer_album("Northlight", "Other Water", _read({"deezer": DEEZER})[1]) == ""
    # Apple names an EP in the album's name, and its address carries a tracking part.
    assert apple_album("Northlight", "Low Water", _read({"itunes": APPLE})[1]) == "https://music.apple.com/us/album/low-water/2"
    assert apple_album("Northlight", "Low Water", _read({})[1]) == ""


def test_musicbrainz_is_asked_for_the_known_edition_and_a_service_it_names_is_not_searched_again():
    known = {"relations": [{"url": {"resource": "https://www.deezer.com/album/77"}}]}
    asked, read = _read({"itunes": APPLE})
    paths = []
    links = album_links({"artist": "Northlight", "title": "Low Water", "release_mbid": "m-1"}, read=read,
                        musicbrainz=lambda path: paths.append(path) or known)
    assert links == {"deezer": "https://www.deezer.com/album/77", "apple": "https://music.apple.com/us/album/low-water/2"}
    assert paths == ["release/m-1?inc=url-rels&fmt=json"] and all("deezer" not in url for url in asked)
    # An album MusicBrainz has no edition of is searched by name at both.
    asked, read = _read({"deezer": DEEZER})
    assert album_links({"artist": "Northlight", "title": "Low Water", "release_mbid": None}, read=read,
                       musicbrainz=lambda path: 1 / 0) == {"deezer": "https://www.deezer.com/album/3"}
    assert len(asked) == 2


def test_an_album_no_service_has_yet_gets_the_pages_of_its_songs_that_are_out():
    songs = {"track?": {"data": [{"artist": {"name": "Northlight"}, "title": "First Light", "link": "https://www.deezer.com/track/5"}]},
             "entity=song": {"results": [{"artistName": "Northlight", "trackName": "First Light",
                                          "trackViewUrl": "https://music.apple.com/us/album/first-light/8?i=9&uo=4"}]}}
    asked, read = _read(songs)
    found = song_links("Northlight", ["First Light", "Second Light", "First Light", ""], read=read)
    assert found == {"First Light": {"deezer": "https://www.deezer.com/track/5",
                                     "apple": "https://music.apple.com/us/album/first-light/8?i=9"}}
    assert len(asked) == 4, "each song once at each service"
    # However long the album, only its first songs are asked about.
    asked, read = _read({})
    assert song_links("Northlight", [f"Song {n}" for n in range(40)], read=read) == {}
    assert len(asked) == 2 * TRACKS_ASKED
