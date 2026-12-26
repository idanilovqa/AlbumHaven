"""An album MusicBrainz lists is found however it is tagged: among many releases of one title by its track count,
under a title led by its artist or a year, by more of its songs, and on a release titled otherwise that lists
every song. What fits only in part, or is another version of the songs, is not the album."""
from __future__ import annotations

from music_app.services import musicbrainz_release_identity as identity
from music_app.services.musicbrainz_enrichment import _Mirror
from music_app.services.musicbrainz_evidence import album_signals

SONGS = ["Copper Tide", "Willow Stair", "North Lantern Road", "Ferry in the Fog", "Paper Harbour", "Slow Ember",
         "The Glass Weir", "Moth and Lamp", "Quarry Bells", "Last Boat Home"]
SECONDS = [201, 188, 254, 232, 176, 305, 219, 243, 197, 268]
FEN = {"name": "Fen Arbour", "artist_name": "Fen Arbour", "artist_mbid": "00000000-0000-4000-8000-00000000fe01",
       "join_phrase": ""}


def _id(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def _release(number, title, songs=SONGS, seconds=SECONDS, *, date="1998", credit=FEN, group=None, media=None):
    tracks = [{"position": n, "title": song, "length": length and length * 1000}
              for n, (song, length) in enumerate(zip(songs, seconds), 1)]
    return {"id": _id(number), "title": title, "date": date, "release_group_id": _id(group or number + 500),
            "artist_credit": [credit], "media": media or [{"position": 1, "format": "CD", "tracks": tracks}]}


def _album(title, songs=SONGS, seconds=SECONDS, *, year=1998, discs=None):
    return {"id": 900401, "title": title, "year": year, "tracks": [
        {"id": 9004010 + n, "title": song, "track_number": n, "disc_number": disc, "duration_seconds": length}
        for n, (song, length, disc) in enumerate(zip(songs, seconds, discs or [1] * len(songs)), 1)]}


class Client:
    """A mirror listing ``releases``; a title search returns its first ``page`` in their order."""
    get_json = None

    def __init__(self, releases, page=25):
        self.releases, self.page, self.asked = releases, page, []

    @staticmethod
    def _tracks(release):
        return [track for medium in release["media"] for track in medium["tracks"]]

    def _hit(self, release):
        return {"id": release["id"], "title": release["title"], "date": release["date"],
                "release_group_id": release["release_group_id"], "release_group_title": release["title"],
                "track_count": len(self._tracks(release)), "credits": release["artist_credit"]}

    def search_releases(self, title, *, credit_name=None, phrase=True, as_credited=False, fuzzy=False, track_count=None):
        self.asked.append(("releases", title, credit_name, track_count))
        found = [release for release in self.releases
                 if set(title.casefold().split()) & set(release["title"].casefold().split())
                 and (credit_name is None or credit_name in {part["name"] for part in release["artist_credit"]})
                 and (track_count is None or any(len(medium["tracks"]) == track_count for medium in release["media"])
                      or len(self._tracks(release)) == track_count)]
        return {"classification": "complete", "releases": [self._hit(release) for release in found[:self.page]]}

    def search_release_groups(self, title, artist_name):
        self.asked.append(("groups", title, artist_name))
        return {"classification": "not_found", "release_groups": []}

    def search_recording_releases(self, title):
        self.asked.append(("recordings", title))
        return {"classification": "complete", "releases": [
            self._hit(release) for release in self.releases
            if any(title.casefold() in track["title"].casefold() for track in self._tracks(release))]}

    def lookup_release_tracklist(self, release_id):
        return {"classification": "complete", "release": next(r for r in self.releases if r["id"] == release_id)}

    def lookup_artist(self, mbid):
        return {"classification": "not_found", "artist": None}


def _found(album, releases, local_name, **client):
    return identity._credited_release(album, local_name, _Mirror(Client(releases, **client), 60))


OTHERS = [_release(n, "Harbour", [f"Song {n}.{k}" for k in range(1, 8)], [100 + k for k in range(7)])
          for n in range(1, 40)]


def test_a_common_title_is_searched_by_the_albums_track_count_too():
    # Forty releases are titled alike and the search lists twenty-five: the one of ten tracks is still found.
    wanted = _release(90, "Harbour", credit={**FEN, "name": "Orin Vale", "artist_name": "Orin Vale"})
    for name in ("Various Artists", "Vale Orin Band"):
        result, _release_found = _found(_album("Harbour"), [*OTHERS, wanted], name)
        assert result["release_mbid"] == wanted["id"], name


def test_every_release_of_the_albums_track_count_is_compared_before_one_of_other_titles_decides():
    # Five foreign editions have the same recordings' lengths and other titles; the sixth lists the album's own.
    foreign = [_release(n, "Harbour", [f"Lied {k}" if k > 3 else SONGS[k - 1] for k in range(1, 11)], SECONDS)
               for n in range(41, 46)]
    wanted = _release(91, "Harbour", date="2002")
    result, _release_found = _found(_album("Harbour"), [*foreign, wanted], "Various Artists")
    assert result["release_mbid"] == wanted["id"]


def test_a_title_led_by_its_artist_is_searched_without_the_name():
    wanted = _release(92, "Paper Harbour Lights")
    client = Client([wanted])
    result, _found_release = identity._credited_release(
        _album("Fen Arbour Paper Harbour Lights"), "Fen Arbour", _Mirror(client, 60))
    assert result["release_mbid"] == wanted["id"]
    assert client.asked[0][1] == "Paper Harbour Lights"
    # A title that is the name alone is searched as it is.
    client = Client([])
    identity._credited_release(_album("Fen Arbour"), "Fen Arbour", _Mirror(client, 60))
    assert client.asked[0][1] == "Fen Arbour"


def test_the_releases_own_year_in_a_local_title_names_no_other_version():
    album = {"title": "1998 - Paper Harbour"}
    assert not identity._names_another_version(album, {"title": "Paper Harbour", "date": "1998-05-01"})
    assert identity._names_another_version(album, {"title": "Paper Harbour", "date": "2011"})
    assert identity._names_another_version(album, {"title": "Paper Harbour"})


def test_songs_named_with_their_performers_are_sampled_by_the_songs_alone():
    names = ["Orin Vale", "The Kiln", "Moss & Fern"]
    album = _album("Collected", [f"{names[n % 3]} - {song}" for n, song in enumerate(SONGS)])
    assert set(identity.sampled_titles(album)) <= set(SONGS)
    # One dashed title among plain ones is that song's own title.
    album = _album("Collected", ["Willow - Stair of Rain", *SONGS[1:]])
    assert "Willow - Stair of Rain" in identity.sampled_titles(album)


def test_songs_are_sampled_again_when_the_first_ones_find_nothing():
    # The four longest titles are misspelt in the tags; the next four are not.
    misspelt = {"North Lantern Road": "Nroth Lantren Raod Main Theme", "Ferry in the Fog": "Frery In Teh Fgo Theme",
                "Paper Harbour": "Papre Harbuor Second Theme", "Last Boat Home": "Lsat Baot Hoem End Theme"}
    wanted = _release(93, "The Weir Suite")
    client = Client([wanted])
    result, release = identity._recording_sample_release(
        _album("Unrelated Tag", [misspelt.get(song, song) for song in SONGS]), _Mirror(client, 60), {})
    assert [kind for kind, *_rest in client.asked].count("recordings") == 8
    assert result and result["release_mbid"] == wanted["id"] and release["id"] == wanted["id"]


def test_a_group_with_no_edition_of_the_album_gives_way_to_the_release_its_songs_find():
    # The artist's own group lists another recording; the release holding every song is titled the same.
    wanted = _release(94, "Harbour")
    results = [{"local_album_id": 900401, "local_title": "Harbour", "state": "release_group", "diagnostic": None,
                "signals": ["track_list"], "release_group_mbid": _id(700), "release_mbid": None}]
    releases = {}
    client = Group([wanted])
    client.editions = [_edition(79, [f"Other {n}" for n in range(10)], SECONDS)]
    identity._sample_unresolved([_album("Harbour")], results, releases, _Mirror(client, 60),
                                credited=lambda release: True)
    assert (results[0]["state"], results[0]["release_mbid"]) == ("release", wanted["id"]) and wanted["id"] in releases


def test_a_group_is_kept_when_its_songs_find_only_a_longer_release():
    longer = _release(95, "Harbour Collection", [*SONGS, "Extra One", "Extra Two"], [*SECONDS, 100, 100])
    before = {"local_album_id": 900401, "local_title": "Harbour", "state": "release_group", "diagnostic": None,
              "signals": ["track_list"], "release_group_mbid": _id(700), "release_mbid": None}
    results = [dict(before)]
    identity._sample_unresolved([_album("Harbour")], results, {}, _Mirror(Client([longer]), 60),
                                credited=lambda release: True)
    assert results == [before]


def test_a_release_titled_otherwise_that_lists_every_song_in_order_is_the_artists_album():
    # A translated title, and lengths a few seconds off as another rip's: every title agrees at its place.
    wanted = _release(96, "Solo Recordings", seconds=[s - 4 if n != 9 else s for n, s in enumerate(SECONDS)])
    album = _album("Einspielungen")
    for credited, state in ((True, "release"), (False, "unresolved")):
        results = [identity._unresolved(album, "no_title_match")]
        identity._sample_unresolved([album], results, {}, _Mirror(Client([wanted]), 60),
                                    credited=lambda release, credited=credited: credited)
        assert results[0]["state"] == state


def test_a_longer_release_neither_titled_nor_credited_like_the_album_does_not_decide_it():
    longer = _release(97, "Contemporary Rhythms", [*SONGS, "Hidden Weir"], [*SECONDS, 150])
    album = _album("Giants")
    results = [identity._unresolved(album, "tracks_differ")]
    identity._sample_unresolved([album], results, {}, _Mirror(Client([longer]), 60), credited=lambda release: False)
    assert results[0]["state"] == "unresolved"


def test_an_artist_tag_repeating_the_album_title_names_no_artist():
    wanted = _release(98, "Harbour", credit={**FEN, "name": "Orin Vale", "artist_name": "Orin Vale"},
                      seconds=[s + (9 if n in (2, 5) else 1) for n, s in enumerate(SECONDS)])
    result, _found_release = _found(_album("Harbour"), [wanted], "Harbour")
    assert result["release_mbid"] == wanted["id"]
    # The title and year alone never make another act's release the album.
    other = _release(99, "Harbour", [f"Other {n}" for n in range(10)], [90 + n for n in range(10)])
    result, _found_release = _found(_album("Harbour"), [other], "Harbour")
    assert result["state"] == "unresolved"


def test_a_part_of_a_release_with_many_files_it_lacks_is_no_copy_of_it():
    remote = {"tracks": [{"title": song, "length": length * 1000} for song, length in zip(
        [*SONGS, *(f"Cue {n}" for n in range(20))], [*SECONDS, *(60 + n for n in range(20))])]}
    held = _album("Harbour", [*SONGS[:7], "Reel One"], [*SECONDS[:7], 411])
    assert "partial_copy" in album_signals(held, remote)
    lacking = _album("Harbour", [*SONGS[:7], "Reel One", "Reel Two", "Reel Three"], [*SECONDS[:7], 411, 422, 433])
    assert not album_signals(lacking, remote) & {"partial_copy", "incomplete"}


def _edition(number, songs, seconds, discs=None, date="1998"):
    media, start = [], 0
    for position, size in enumerate(discs or [len(songs)], 1):
        media.append({"position": position, "tracks": [
            {"position": n, "title": song, "length": length and length * 1000}
            for n, (song, length) in enumerate(zip(songs[start:start + size], seconds[start:start + size]), 1)]})
        start += size
    return {"id": _id(number), "title": "Harbour", "date": date, "media": media}


def test_a_few_songs_of_a_longer_edition_in_another_order_are_no_edition_of_it():
    album = _album("Harbour", [SONGS[6], SONGS[1], SONGS[4]], [SECONDS[6], SECONDS[1], SECONDS[4]])
    assert identity.closest_edition(album, [_edition(60, SONGS, SECONDS)]) is None
    in_order = _album("Harbour", [SONGS[1], SONGS[4], SONGS[6]], [SECONDS[1], SECONDS[4], SECONDS[6]])
    assert identity.closest_edition(in_order, [_edition(60, SONGS, SECONDS)])["id"] == _id(60)


def test_remixes_are_no_copy_of_the_album_and_live_songs_none_of_its_instrumentals():
    remixes = _album("Harbour Remixes", [f"{song} (Kiln Remix)" for song in SONGS])
    assert identity.closest_edition(remixes, [_edition(61, SONGS, [None] * 10)]) is None
    live = _album("Harbour", [f"{song} (live in Vale)" for song in SONGS])
    assert identity.closest_edition(live, [_edition(62, [f"{song} (instrumental)" for song in SONGS], SECONDS)]) is None
    # The same version, or a version only the tags name, is.
    assert identity.closest_edition(live, [_edition(63, SONGS, SECONDS)])["id"] == _id(63)


def test_a_local_disc_the_release_lacks_takes_the_edition_that_has_it():
    # The files' second disc is the deluxe edition's: the one-disc edition fits the first disc alone.
    extra = [f"Demo {word}" for word in ("Alder", "Birch", "Cedar", "Dogwood", "Elm")]
    songs, seconds = [*SONGS, *extra], [*SECONDS, 111, 122, 133, 144, 155]
    album = _album("Harbour", songs, seconds, discs=[1] * 10 + [2] * 5)
    for n, track in enumerate(album["tracks"][10:], 1):
        track["track_number"] = n
    plain = _edition(64, SONGS, SECONDS)
    deluxe = _edition(65, [*songs, "Radio Edit"], [*seconds, 90], discs=[10, 5, 1], date="2004")
    assert identity.edition_holding_every_disc(album, plain, [plain, deluxe]) == deluxe
    # Loose extra files beside a release's own songs keep it.
    loose = _album("Harbour", songs[:12], seconds[:12])
    assert identity.edition_holding_every_disc(loose, plain, [plain, deluxe]) is None


def test_a_release_only_on_a_video_disc_is_compared_by_its_tracks():
    from music_app.services.musicbrainz_client import _group_release

    def raw(formats):
        return {"id": _id(66), "title": "Harbour", "media": [
            {"position": n, "format": media_format, "track-count": 2,
             "tracks": [{"title": "One", "length": 1000}, {"title": "Two", "length": 2000}]}
            for n, media_format in enumerate(formats, 1)]}

    assert [len(medium["tracks"]) for medium in _group_release(raw(["DVD"]))["media"]] == [2]
    assert [medium["position"] for medium in _group_release(raw(["CD", "DVD"]))["media"]] == [1]


def test_an_edition_lacking_several_files_and_mostly_missing_locally_is_not_the_closest():
    album = _album("Harbour", [*SONGS[:7], "Reel One", "Reel Two", "Reel Three"], [*SECONDS[:7], 411, 422, 433])
    longer = _edition(70, [*SONGS, *(f"Cue {n}" for n in range(20))], [*SECONDS, *(60 + n for n in range(20))])
    assert identity.closest_edition(album, [longer]) is None
    # An edition of about the album's size, or one lacking a single file, still is.
    assert identity.closest_edition(album, [_edition(71, SONGS, SECONDS)])["id"] == _id(71)
    assert identity.closest_edition(_album("Harbour", [*SONGS[:2], "Reel One"], [*SECONDS[:2], 411]),
                                    [longer])["id"] == _id(70)


def test_among_editions_pairing_the_files_alike_the_one_listing_their_version_is_closest():
    live = _album("Harbour", [f"{song} (live in Vale)" for song in SONGS[:2]], SECONDS[:2])
    plain = _edition(72, SONGS, SECONDS)
    bonus = _edition(73, [*SONGS[2:], *(f"{song} (live)" for song in SONGS[:2]), "Interview", "Trailer"],
                     [*SECONDS[2:], *SECONDS[:2], 50, 60])
    assert identity.closest_edition(live, [plain, bonus])["id"] == _id(73)


def test_a_group_none_of_whose_editions_pairs_a_third_of_the_files_is_not_the_album():
    album = _album("Harbour", [SONGS[0], *(f"Reel {n}" for n in range(1, 10))], [SECONDS[0], *range(301, 310)])
    editions = [_edition(74, SONGS, SECONDS)]
    assert identity.unlike_every_edition(album, editions)
    assert not identity.unlike_every_edition(_album("Harbour", [*SONGS[:4], *(f"Reel {n}" for n in range(6))]), editions)


def test_a_few_files_that_fit_a_one_disc_edition_are_not_a_later_sets_disc():
    album = _album("Harbour", SONGS[:1], SECONDS[:1], year=1996)
    later = _edition(75, SONGS, SECONDS, discs=[4, 6], date="2021")
    first = _edition(76, SONGS, SECONDS, date="1996")
    assert identity.one_disc_edition(album, later["media"][0], [later, first], 1996) == first
    # As well: within a second of the set's disc.
    near = _edition(76, SONGS, [s + 1 for s in SECONDS], date="1996")
    assert identity.one_disc_edition(album, later["media"][0], [later, near], 1996) == near
    # The set's disc fits its files better: it keeps them.
    apart = _edition(77, SONGS, [s + 9 for s in SECONDS], date="1996")
    assert identity.one_disc_edition(album, later["media"][0], [later, apart], 1996) is None


def test_a_suite_part_agrees_with_its_song_after_a_numeral():
    songs = ["Preludium", 'Suite "The Mason" I - Arches', "Interval - Stone", 'Suite "The Mason" II - Vaults',
             "Interval - Glass", 'Suite "The Mason" III - Spires', "Interval - Oak", 'Suite "The Mason" IV - Bells']
    listed = ["Preludium", "I. Arches", "Interval", "II. Vaults", "Interval", "III. Spires", "Interval", "IV. Bells"]
    seconds = [600, 289, 142, 211, 100, 454, 162, 805]
    remote = {"tracks": [{"title": title, "length": (162 if n == 4 else length) * 1000}
                         for n, (title, length) in enumerate(zip(listed, seconds))]}
    assert {"track_count", "track_list"} <= album_signals(_album("The Mason", songs, seconds), remote)


def test_a_short_release_of_another_credit_needs_its_titles_year_and_near_lengths():
    credit = {**FEN, "name": "Orin Vale", "artist_name": "Orin Vale"}
    wanted = _release(78, "Paper Harbour", ["Paper Harbour", "Paper Harbour (Kiln remix)"], [399, 170], date="2016", credit=credit)
    album = _album("Paper Harbour", ["Paper Harbour", "Paper Harbour"], [405, 170], year=2016)
    result, _release_found = _found(album, [wanted], "Choir of Lamps")
    assert result["release_mbid"] == wanted["id"] and "artist_differs" in result["signals"]
    for other in ({**album, "year": 2009}, _album("Paper Harbour", ["Paper Harbour"] * 2, [425, 170], year=2016)):
        assert _found(other, [wanted], "Choir of Lamps")[0]["state"] == "unresolved"
    # No year on either side is no agreement.
    assert _found({**album, "year": None}, [{**wanted, "date": None}], "Choir of Lamps")[0]["state"] == "unresolved"


def test_a_sets_disc_is_kept_when_the_one_disc_edition_cannot_be_read():
    album = _album("Harbour", SONGS[:1], SECONDS[:1], year=1996)
    later = {**_release(75, "Harbour", date="2021", group=800), "media": _edition(75, SONGS, SECONDS, [4, 6])["media"]}
    first = _edition(76, SONGS, SECONDS, date="1996")

    class Browse(Client):
        found = True

        def release_group_editions(self, _group):
            return {"classification": "complete", "releases": [{**later, "date": "2021"}, first]}

        def lookup_release_tracklist(self, _release):
            return {"classification": "complete" if self.found else "not_found",
                    "release": {**first, "release_group_id": _id(800)} if self.found else None}

    for found, release_id, disc in ((True, _id(76), None), (False, _id(75), 1)):
        client = Browse([])
        client.found = found
        result = {"release_group_mbid": _id(800), "disc_position": 1, "signals": ["incomplete", "durations"]}
        identity._choose_edition(album, result, later, _Mirror(client, 20), {}, {}, ("", ""), original_year=1996)
        assert (result["release_mbid"], result["disc_position"]) == (release_id, disc)


def test_a_compilation_settled_on_no_release_is_searched_by_its_songs_too():
    # Nine foreign editions of the album's track count fill the comparison; its songs lead to its own edition.
    foreign = [_release(n, "Harbour", [f"Lied {k}" if k > 7 else SONGS[k - 1] for k in range(1, 11)], SECONDS)
               for n in range(41, 50)]
    wanted = _release(91, "Harbour", date="2006")
    result, _release_found = _found(_album("Harbour"), [*foreign, wanted], "Various Artists")
    assert result["release_mbid"] == wanted["id"]


class Group(Client):
    """A mirror whose release group ``_id(700)`` lists ``editions``."""
    editions = ()

    def lookup_release_group(self, group):
        return {"classification": "complete", "release_group": {"id": group, "title": "Harbour",
                                                                "first_release_date": "1998"}}

    def release_group_editions(self, _group):
        return {"classification": "complete", "releases": list(self.editions)}


def _grouped(signals, title="exact"):
    return {"local_album_id": 900401, "local_title": "Harbour", "state": "release_group", "diagnostic": None,
            "signals": signals, "release_group_mbid": _id(700), "release_mbid": None, "title_agreement": title}


def test_a_group_whose_edition_holds_more_of_the_files_is_not_given_up():
    # The group's double edition holds all ten songs; the release the songs find lists nine and no lengths.
    other = _release(80, "Ruobrah", [*SONGS[:9], "Radio Talk"], [None] * 10)
    client = Group([other])
    client.editions = [_edition(81, [*SONGS, *(f"Second {n}" for n in range(12))], [*SECONDS, *range(100, 112)], [10, 12])]
    results = [_grouped(["track_list"])]
    identity._sample_unresolved([_album("Harbour")], results, {}, _Mirror(client, 60), credited=lambda release: True)
    assert results == [_grouped(["track_list"])]


def _completed(album, result, editions):
    client = Group([])
    client.editions = editions
    identity._complete([album], [result], _Mirror(client, 60), {}, names=("Fen Arbour",))
    return result


def test_a_group_proven_by_its_lengths_is_kept_though_no_title_pairs():
    unnamed = _album("Harbour", [f"Untitled {n}" for n in range(1, 11)])
    kept = _completed(unnamed, _grouped(["durations", "lengths_proven", "track_count"], "partial"),
                      [_edition(82, SONGS, SECONDS)])
    assert kept["state"] == "release_group"


def test_files_in_another_order_are_never_a_much_longer_editions_copy():
    order = [6, 1, 4, 0, 3, 2, 5, 9, 7, 8]
    album = _album("Harbour", [SONGS[n] for n in order], [SECONDS[n] for n in order])
    longer = _edition(83, [*SONGS, *SONGS], [*SECONDS, *SECONDS], [10, 10])
    assert identity.closest_edition(album, [longer], reordered=True) is None


def test_a_group_sharing_a_few_songs_with_an_album_of_others_is_not_it():
    album = _album("Harbour", [*SONGS[:7], "Reel One", "Reel Two", "Reel Three"], [*SECONDS[:7], 411, 422, 433])
    longer = _edition(84, [*SONGS, *(f"Cue {n}" for n in range(20))], [*SECONDS, *(60 + n for n in range(20))])
    assert _completed(album, _grouped(["track_list", "year"]), [longer])["state"] == "unresolved"


def test_files_without_track_numbers_are_in_no_other_order():
    order = [6, 1, 4, 0, 3, 2, 5, 9, 7, 8]
    album = _album("Harbour", [SONGS[n] for n in order], [SECONDS[n] for n in order])
    for track in album["tracks"]:
        track["track_number"] = None
    longer = _edition(83, [*SONGS, *(f"Second {n}" for n in range(12))], [*SECONDS, *range(100, 112)])
    assert identity.closest_edition(album, [longer], reordered=True)["id"] == _id(83)


def test_a_group_sharing_a_third_of_its_songs_still_names_the_album():
    album = _album("Harbour", [*SONGS[:4], "Reel One", "Reel Two", "Reel Three"], [*SECONDS[:4], 411, 422, 433])
    listed = _edition(85, [*SONGS, "Cue 1", "Cue 2"], [*SECONDS, 61, 62])
    assert _completed(album, _grouped(["track_list", "year"]), [listed])["state"] == "release_group"


def test_an_earlier_album_sharing_songs_with_one_matched_in_full_does_not_take_its_group():
    whole = {**_grouped(["track_count", "track_list"]), "local_album_id": 1, "state": "release", "release_mbid": _id(86)}
    evidence = {"group": {"id": _id(700)}, "remote": {"first_release_date": "1994"}}
    for year, state in ((1991, "unresolved"), (1994, "release_group")):
        results = [dict(whole), _grouped(["track_list"])]
        identity._earlier_partial_copies([_album("Harbour", year=1994), _album("Harbour", year=year)],
                                         [evidence, evidence], results)
        assert (results[0]["state"], results[1]["state"]) == ("release", state)


def test_a_compilation_found_by_its_track_count_is_asked_for_nothing_more():
    wanted = _release(90, "Harbour")
    client = Client([*OTHERS, wanted])
    result, _release_found = identity._credited_release(_album("Harbour"), "Various Artists", _Mirror(client, 60))
    assert result["release_mbid"] == wanted["id"]
    assert client.asked == [("releases", "Harbour", None, 10)]


def test_more_songs_are_sampled_only_when_the_first_led_to_no_release():
    # The first songs lead to a release that does not fit: more songs would lead to it again.
    longest = sorted(SONGS, key=lambda song: -len(song))[:4]
    other = _release(87, "Lantern Hits", [*longest, *(f"Hit {n}" for n in range(14))], [90 + n for n in range(18)])
    client = Client([other])
    assert identity._recording_sample_release(_album("Harbour"), _Mirror(client, 60), {}) == (None, None)
    assert len(client.asked) == 4


def test_two_versions_of_one_song_swapped_leave_the_release_the_albums():
    # Three remixes of one song: the tags number two of them the other way round.
    names = ["Copper Tide (Kiln Remix)", "Copper Tide (Moss Remix)", "Copper Tide (Fern Remix)", *SONGS[1:6]]
    seconds = [216, 287, 480, 364, 332, 321, 274, 378]
    swapped = _release(89, "Tide Remixed", [names[1], names[0], *names[2:]], [287, 216, *seconds[2:]])
    result, _found_release = identity._recording_sample_release(
        _album("Remix Subscription", names, seconds), _Mirror(Client([swapped]), 60), {})
    assert result["release_mbid"] == swapped["id"]


def test_every_song_in_order_at_other_lengths_is_another_recording():
    # A concert of the whole album: the same songs, most of them a minute longer.
    concert = _release(88, "Evening at the Weir", SONGS, [s + 60 for s in SECONDS])
    assert identity._recording_sample_release(_album("Harbour"), _Mirror(Client([concert]), 60), {}) == (None, None)


def test_another_artists_title_costs_no_search_more_than_before():
    # Another artist's release decides only with the album's track count: that search stands for the plain one.
    client = Client([])
    identity._credited_release(_album("Harbour"), "Choir of Lamps", _Mirror(client, 60))
    titled = [entry for entry in client.asked if entry[0] == "releases" and entry[2] is None]
    assert [entry[3] for entry in titled] == [10, None]


def test_more_songs_are_sampled_when_the_first_share_a_release_only_by_two():
    longest = sorted(SONGS, key=lambda song: -len(song))
    weak = _release(89, "Lantern Hits", [*longest[:2], *(f"Hit {n}" for n in range(16))], [90 + n for n in range(18)])
    misspelt = [f"{song} xq" if song in longest[:4] else song for song in SONGS]
    wanted = _release(90, "Weir Suite")
    album = _album("Unrelated Tag", misspelt)

    class Weak(Client):
        def search_recording_releases(self, title):
            found = super().search_recording_releases(title)
            return {**found, "releases": [self._hit(weak)]} if title in {f"{song} xq" for song in longest[:2]} else found

    result, _found_release = identity._recording_sample_release(album, _Mirror(Weak([weak, wanted]), 60), {})
    assert result["release_mbid"] == wanted["id"]


def test_the_year_of_an_albums_edition_refuses_no_release_of_another_year():
    # Mastered in 2005, released in 2006; the plain title's own year still tells versions apart.
    original = _release(95, "Harbour", SONGS[:7], SECONDS[:7], date="1981", group=700)
    remaster = _release(96, "Harbour", date="2006-03-27", group=700)
    result, _found_release = _found(_album("Harbour (2005 remaster)", year=2006), [original, remaster], "Fen Arbour")
    assert (result["state"], result["release_mbid"]) == ("release", remaster["id"])
    result, _found_release = _found(_album("Harbour (2005 Version)", year=2006), [original, remaster], "Fen Arbour")
    assert result["state"] == "unresolved"
    # Of editions listing the same songs, the one of that year.
    of_that_year = _release(97, "Harbour", date="2005", group=700)
    result, _found_release = _found(_album("Harbour (2005 remaster)"), [_release(94, "Harbour", group=700), remaster, of_that_year],
                                    "Fen Arbour")
    assert result["release_mbid"] == of_that_year["id"]


def test_a_request_the_budget_refuses_is_no_answer_that_no_release_is_titled_so():
    # The credit is an alias of the album's artist, and the alias is the request left out.
    credit = {"name": "Orin Vale", "artist_name": "Orin Vale", "artist_mbid": _id(9), "join_phrase": ""}
    album, wanted = _album("Harbour"), _release(98, "Harbour", SONGS, [length + 40 for length in SECONDS], credit=credit)

    class Aliases(Client):
        def search_releases(self, title, *, credit_name=None, **options):
            return super().search_releases(title, **options)

    class Budget(_Mirror):
        def call(self, method, *args, **kwargs):
            if method == "lookup_artist":
                self.remaining = 0
            return super().call(method, *args, **kwargs)

    outcome = identity._resolve_by_credit([album], "Lantern Quay", Budget(Aliases([wanted]), 60))
    assert outcome["albums"][0]["diagnostic"] == "budget_exhausted"


def test_a_release_decided_without_asking_for_the_editions_of_its_group_is_unfinished():
    plain, album = _release(99, "Harbour", SONGS[:9], SECONDS[:9]), _album("Harbour (Deluxe Edition) - Disc 1")
    deluxe = {**_release(100, "Harbour", date="2004", group=599), "disambiguation": "deluxe edition"}
    deluxe["media"] = [*deluxe["media"], {"position": 2, "format": "CD", "tracks": [
        {"position": 1, "title": "Copper Tide (live)", "length": 300000}]}]

    class Groups(Client):
        def lookup_release_group(self, group_id):
            return {"classification": "complete", "release_group": {"mbid": group_id, "title": "Harbour"}}

        def release_group_editions(self, _group_id):
            return {"classification": "complete", "releases": [plain, deluxe]}

        def original_release_id(self, _group_id):
            return {"classification": "not_found"}

    class Budget(_Mirror):
        def call(self, method, *args, **kwargs):
            if method in refused:
                self.remaining = 0
            return super().call(method, *args, **kwargs)

    def decided():
        result = {"local_album_id": album["id"], "local_title": album["title"], "state": "release",
                  "release_group_mbid": _id(599), "release_mbid": plain["id"], "disc_position": None,
                  "signals": ["durations", "superset", "track_list"], "diagnostic": None, "title_agreement": "exact"}
        return identity._complete([album], [result], Budget(Groups([plain, deluxe]), 60), {plain["id"]: plain},
                                  names=("Fen Arbour",))["albums"][0]

    for refused, release, unfinished in (((), deluxe, None), (("release_group_editions",), plain, True)):
        result = decided()
        assert (result["release_mbid"], result.get("unfinished")) == (release["id"], unfinished)
