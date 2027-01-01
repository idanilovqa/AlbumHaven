"""The facts below an album's tracks: lineup, guests, credits, trivia and release. No database, no provider."""
import itertools

import pytest

from music_app.services.album_details_facts import FACT_ORDER, album_facts, release_facts


def mbid(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def artist(kind, number, name, *attributes, **extra):
    return {"target-type": "artist", "type": kind, "attributes": list(attributes),
            "artist": {"id": mbid(number), "name": name}, **extra}


def place(kind, name, area=None):
    return {"target-type": "place", "type": kind, "attributes": [], "place": {
        "id": mbid(900), "name": name, "area": {"name": area} if area else None}}


def label_right(kind, name, year):
    return {"target-type": "label", "type": kind, "attributes": [], "begin": year, "label": {"id": mbid(800), "name": name}}


def written(*credits):
    return {"target-type": "work", "type": "performance", "attributes": [], "work": {
        "id": mbid(700), "title": "A Song", "relations": list(credits)}}


def payload(*tracks, relations=(), labels=(("Tidewater Records", "TWR 021"),)):
    """A release of one CD; ``tracks``: each track's recording relations."""
    return {"id": mbid(1), "label-info": [{"label": {"id": mbid(800), "name": name}, "catalog-number": number}
                                          for name, number in labels],
            "relations": list(relations), "media": [{"position": 1, "tracks": [
                {"title": f"Song {n}", "recording": {"id": mbid(100 + n), "title": f"Song {n}", "relations": list(given)}}
                for n, given in enumerate(tracks, 1)]}]}


def stored(read, *, date="2004-03-12", country="DE", formats=("CD",), pairing=None, disc=None):
    """What the album's one read returns of its MusicBrainz release."""
    tracks = sum(count for _position, count in read["media_tracks"]) if read else 0
    return {**(read or {}), "release_date": date, "country": country, "formats": list(formats), "disc_position": disc,
            "track_pairing": [{"disc_number": 1, "track_number": n, "release_disc": disc or 1, "release_position": n}
                              for n in range(1, tracks + 1)] if pairing is None else pairing}


def texts(facts, key):
    """A section's lines: a person as "Ada Birk – vocals (track 2)", names beside a name of their own as
    "Produced by: Lena Frost; Jonas Reed"."""
    def line(item):
        if "roles" in item:
            return f"{item['name']}{' – ' + item['roles'] if item['roles'] else ''}{' (' + item['on'] + ')' if item['on'] else ''}"
        return item["text"] if "text" in item else f"{item['label']}: {'; '.join(item['names'])}"
    return [line(item) for item in facts.get(key, [])]


SINGER = artist("vocal", 1, "Tomas Vale", "lead vocals")
DRUMS = artist("instrument", 2, "Petr Sand", "drums (drum set)")
CELLO = artist("instrument", 3, "Yusuf Arden", "cello", "guest")
FULL = payload(*[[SINGER, DRUMS, *([CELLO] if n in (3, 8) else []), written(
    artist("composer", 1, "Tomas Vale"), artist("lyricist", 4, "Ines Korda"))] for n in range(1, 9)], relations=[
        artist("producer", 5, "Lena Frost"), artist("mix", 5, "Lena Frost"), artist("mastering", 6, "Jonas Reed"),
        artist("illustration", 7, "Mira Holt"), artist("photography", 8, "Otto Lens"),
        place("recorded at", "Millpond Studio", "Bergen"),
        label_right("phonographic copyright", "Tidewater Records", "2004"),
        artist("copyright", 9, "Northern Lantern", begin="2004")])


# --- MusicBrainz ----------------------------------------------------------------------------------------------------

def test_a_release_with_everything_says_everything_once():
    facts = album_facts({"musicbrainz": stored(release_facts(FULL))})
    assert texts(facts, "lineup") == ["Tomas Vale – vocals", "Petr Sand – drums"]
    assert texts(facts, "guests") == ["Yusuf Arden – cello (tracks 3, 8)"]
    assert texts(facts, "credits") == [
        "Music by: Tomas Vale", "Lyrics by: Ines Korda", "Produced by: Lena Frost", "Recorded at: Millpond Studio, Bergen",
        "Mixed by: Lena Frost", "Mastered by: Jonas Reed", "Cover art by: Mira Holt"]
    assert texts(facts, "release") == ["Released: 12 March 2004", "℗ 2004 Tidewater Records", "© 2004 Northern Lantern"]
    # What belongs to one edition is not the album's: its country, its format, its catalogue number.
    assert not any(word in str(facts["release"]) for word in ("Germany", "CD", "TWR 021"))
    assert list(facts) == ["lineup", "guests", "credits", "release"]


def test_nothing_known_gives_no_section_and_never_the_word():
    for given in ({}, {"musicbrainz": None}, {"musicbrainz": stored(None, date=None, country=None, formats=())},
                  # The year alone is in the album's title line already.
                  {"musicbrainz": stored(None, date="2004", country=None, formats=())},
                  {"musicbrainz": stored(release_facts(payload([artist("vocal", 1, "[unknown]")], labels=[("[no label]", "[none]")])),
                                         date=None, country="XU", formats=())}):
        assert album_facts(given) == {}


def test_a_release_not_read_yet_still_says_when_it_came_out():
    assert album_facts({"musicbrainz": stored(None)}) == {
        "release": [{"label": "Released", "names": ["12 March 2004"]}]}


@pytest.mark.parametrize("date, shown", [
    ("2004-03", ["Released: March 2004"]), ("2004", []), (None, [])])
def test_a_date_is_given_as_far_as_it_is_known(date, shown):
    facts = album_facts({"musicbrainz": stored(None, date=date, country=None)})
    assert texts(facts, "release") == shown


def test_a_label_stands_once_and_neither_its_numbers_nor_the_format_are_the_albums():
    read = release_facts(payload([], labels=[("Tidewater", "T 1"), ("Tidewater", "T 2"), ("Other", None)]))
    facts = album_facts({"musicbrainz": stored(read, date=None, country=None, formats=["CD", "CD", "DVD", None])})
    assert texts(facts, "release") == ["Label: Tidewater; Other"]


def test_a_label_under_two_of_its_names_stands_once_under_the_first():
    names = [("Pier", "P 1"), ("Pier Records", None), ("Pier Records Ltd.", None), ("Pier Nine", None)]
    read = release_facts(payload([], labels=names))
    undated = album_facts({"musicbrainz": stored(read, date=None, country=None, formats=())})
    assert texts(undated, "release") == ["Label: Pier; Pier Nine"]
    dated = album_facts({"musicbrainz": stored(read, date="2014-01-01", country=None, formats=())})
    assert texts(dated, "release") == ["Released: 1 January 2014", "© 2014 Pier", "© 2014 Pier Nine"]
    # The owner is the label, whichever of its names each is given under, and an owner is named once under each sign.
    owned = release_facts(payload([], labels=names[:2], relations=[
        label_right("phonographic copyright", "Pier Records", "2004"), label_right("phonographic copyright", "Pier", "2004")]))
    assert texts(album_facts({"musicbrainz": stored(owned, date=None, country=None, formats=())}), "release") == [
        "℗ 2004 Pier Records"]


def test_an_album_that_is_one_disc_of_a_box_gets_that_discs_people_only():
    two = payload([SINGER])
    two["media"].append({"position": 2, "tracks": [{"title": "Other", "recording": {
        "id": mbid(300), "title": "Other", "relations": [DRUMS]}}]})
    facts = album_facts({"musicbrainz": stored(release_facts(two), disc=2, pairing=[
        {"disc_number": 1, "track_number": 1, "release_disc": 2, "release_position": 1}])})
    assert texts(facts, "lineup") == ["Petr Sand – drums"]


def test_numbers_are_the_files_own_and_name_the_disc_where_there_are_several():
    read = release_facts(payload([SINGER, CELLO], [SINGER], [SINGER]))
    pairing = [{"disc_number": disc, "track_number": track, "release_disc": 1, "release_position": position}
               for position, (disc, track) in enumerate([(2, 5), (2, 6), (1, 1)], 1)]
    assert texts(album_facts({"musicbrainz": stored(read, pairing=pairing)}), "guests") == ["Yusuf Arden – cello (CD 2: 5)"]
    # Without a pairing no file is named.
    assert texts(album_facts({"musicbrainz": stored(read, pairing=[])}), "guests") == ["Yusuf Arden – cello"]


def test_neighbouring_tracks_are_a_range_and_a_whole_disc_is_named_alone():
    read = release_facts(payload(*[[SINGER, *([CELLO] if n in (1, 2, 4, 5, 6) else [])] for n in range(1, 9)]))
    assert texts(album_facts({"musicbrainz": stored(read)}), "guests") == ["Yusuf Arden – cello (tracks 1, 2, 4–6)"]
    discs = [{"disc_number": 1 + (n > 3), "track_number": n - 3 * (n > 3), "release_disc": 1, "release_position": n}
             for n in range(1, 9)]
    read = release_facts(payload(*[[SINGER, *([CELLO] if n in (1, 2, 3, 5) else [])] for n in range(1, 9)]))
    assert texts(album_facts({"musicbrainz": stored(read, pairing=discs)}), "guests") == ["Yusuf Arden – cello (CD 1; CD 2: 2)"]


def test_studios_keep_their_towns_apart():
    read = release_facts(payload([], relations=[place("recorded at", "Millpond Studio", "Bergen"), place("recorded at", "Attic")]))
    assert texts(album_facts({"musicbrainz": stored(read)}), "credits") == ["Recorded at: Millpond Studio, Bergen; Attic"]


def test_a_band_with_known_members_has_unmarked_outsiders_of_a_few_tracks_as_guests():
    violin = artist("instrument", 11, "Clara Voss", "violin")
    read = release_facts(payload([SINGER, DRUMS, violin], *[[SINGER, DRUMS]] * 3))
    members = [{"mbid": mbid(1), "name": "Tomas Vale"}, {"mbid": mbid(2), "name": "Petr Sand"}]
    facts = album_facts({"musicbrainz": stored(read), "members": members})
    assert texts(facts, "guests") == ["Clara Voss – violin (track 1)"]
    # One known member says too little of who belongs to the band; nobody is called a guest for it.
    facts = album_facts({"musicbrainz": stored(read), "members": members[:1]})
    assert "guests" not in facts and "Clara Voss – violin (track 1)" in texts(facts, "lineup")


def test_a_credit_of_a_few_tracks_names_them_and_one_of_most_does_not():
    read = release_facts(payload(*[[artist("producer", 5, "Lena Frost")]] * 3, [artist("producer", 6, "Jonas Reed")]))
    assert texts(album_facts({"musicbrainz": stored(read)}), "credits") == ["Produced by: Lena Frost; Jonas Reed (track 4)"]


def test_a_long_line_keeps_every_name_for_the_page_to_fold():
    read = release_facts(payload([written(*[artist("composer", n, f"Writer {n}") for n in range(1, 13)])]))
    assert texts(album_facts({"musicbrainz": stored(read)}), "credits") == [
        "Music by: " + "; ".join(f"Writer {n}" for n in range(1, 13))]


def test_additional_and_executive_producers_are_not_the_producer():
    read = release_facts(payload([], relations=[artist("producer", 5, "Lena Frost", "executive"),
                                                artist("mix", 6, "Jonas Reed", "assistant")]))
    assert "credits" not in album_facts({"musicbrainz": stored(read)})


def test_whose_the_release_is_stands_as_its_source_says_and_else_a_label_owns_it_in_its_year():
    said = payload([], relations=[label_right("phonographic copyright", "Tidewater Records", "2004"),
                                  label_right("copyright", "Northern Lantern", None)], labels=[("Tidewater Records", None)])
    assert texts(album_facts({"musicbrainz": stored(release_facts(said), date="2005-01-01")}), "release") == [
        "Released: 1 January 2005", "℗ 2004 Tidewater Records", "© Northern Lantern"], "as given, both, no year made up"
    only_label = release_facts(payload([], labels=[("Harbour Music AB", None)]))
    assert texts(album_facts({"musicbrainz": stored(only_label, date="2014-01-01", country=None, formats=())}), "release") == [
        "Released: 1 January 2014", "© 2014 Harbour Music AB"]
    # No year is known: the label stands under its own name, without a sign.
    assert texts(album_facts({"musicbrainz": stored(only_label, date=None, country=None, formats=())}), "release") == [
        "Label: Harbour Music AB"]
    # No label: nobody is named an owner.
    nobody = release_facts(payload([], labels=()))
    assert texts(album_facts({"musicbrainz": stored(nobody, date="2014-01-01", country=None)}), "release") == [
        "Released: 1 January 2014"]


def test_an_album_is_called_self_released_only_where_a_source_says_so():
    bare = {"musicbrainz": stored(release_facts(payload([], labels=())), date="2014-01-01", country=None)}
    assert texts(album_facts(bare), "release") == ["Released: 1 January 2014"], "a missing label says nothing"
    for names, said in ((["Not On Label"], []), (["Not On Label (Northern Lantern Self-released)"], ["Label: Self-released"])):
        discogs = {"labels": [{"name": name, "catno": "none"} for name in names]}
        assert texts(album_facts({**bare, "discogs": discogs}), "release") == ["Released: 1 January 2014", *said]
    page = {"web": [web("label", "Self-Released")]}
    assert texts(album_facts(page), "release") == ["Label: Self-released"]
    # Another source names the label: that is the fuller word.
    labelled = stored(release_facts(payload([], labels=[("Harbour Music AB", None)])), date="2014-01-01", country=None, formats=())
    assert texts(album_facts({**page, "musicbrainz": labelled}), "release") == ["Released: 1 January 2014", "© 2014 Harbour Music AB"]


def test_did_you_know_tells_of_the_album_as_a_work_only():
    told = [web("note", text, confidence="low") for text in (
        "The bell was recorded in the harbour.", "The limited edition came on blue vinyl.", "It is the band's third album.")]
    assert [fact["text"] for fact in album_facts({"web": told})["did_you_know"]] == ["The bell was recorded in the harbour."]
    assert album_facts({"web": told[1:]}) == {}


def test_rights_of_single_recordings_count_only_when_most_tracks_share_them():
    mine, other = (label_right("phonographic copyright", name, "1999") for name in ("Mine", "Other"))
    facts = album_facts({"musicbrainz": stored(release_facts(payload([mine], [mine], [other])))})
    assert "℗ 1999 Mine" in texts(facts, "release") and "℗ 1999 Other" not in texts(facts, "release")


def test_a_releases_own_copyright_line_leaves_its_recordings_other_sign_alone():
    mine = label_right("phonographic copyright", "Mine", "1999")
    read = release_facts(payload([mine], [mine], relations=[label_right("copyright", "Whole", "1999")]))
    assert texts(album_facts({"musicbrainz": stored(read)}), "release")[-2:] == ["℗ 1999 Mine", "© 1999 Whole"]


def test_a_band_that_performs_its_own_album_is_not_its_own_lineup():
    entity = payload([artist("performer", 20, "The Band"), SINGER])
    entity["artist-credit"] = [{"artist": {"id": mbid(20), "name": "The Band"}}]
    assert texts(album_facts({"musicbrainz": stored(release_facts(entity))}), "lineup") == ["Tomas Vale – vocals"]


def test_files_without_track_numbers_are_counted_and_never_named():
    read = release_facts(payload([SINGER, CELLO], [SINGER], [SINGER], [CELLO]))
    pairing = [{"disc_number": None, "track_number": track, "release_disc": 1, "release_position": position}
               for position, track in ((1, None), (2, 2), (3, None))] + [
                   {"disc_number": 1, "track_number": 4, "release_disc": 1, "release_position": None}]
    facts = album_facts({"tracks": [[1, None], [1, 2], [None, None]], "musicbrainz": stored(read, pairing=pairing)})
    assert texts(facts, "lineup") == ["Tomas Vale – vocals"] and texts(facts, "guests") == ["Yusuf Arden – cello"]
    release = discogs(("Nils Orr", "Cello", "1"), ("Ada Birk", "Vocals", ""), tracks=3)
    assert texts(album_facts({"tracks": [[1, None], [1, 2], [1, None]], "discogs": release}), "lineup") == [
        "Ada Birk – vocals", "Nils Orr – cello"]


def test_a_source_that_shows_nothing_never_hides_one_that_does():
    facts = album_facts({"musicbrainz": stored(None, date="2004", country=None, formats=()),
                         "web": [web("label", "Small Hours")]})
    assert texts(facts, "release") == ["Label: Small Hours"]


def test_a_box_of_many_tracks_is_kept_small():
    import json
    people = [artist("instrument", n, f"Player {n}", "violin") for n in range(1, 41)]
    read = release_facts(payload(*[people] * 400))
    assert len(json.dumps(read)) < 10_000


# --- Discogs and web pages --------------------------------------------------------------------------------------------

def discogs(*credits, tracks=4, **extra):
    return {"id": 5, "labels": [{"id": 1, "name": "Quiet Label", "catno": "QL-1"}], "country": "Germany",
            "released": "2004-03-12", "formats": [{"name": "CD", "qty": "1", "descriptions": ["Album"]}],
            "tracks": [{"position": str(n), "title": f"Song {n}"} for n in range(1, tracks + 1)],
            "extraartists": [{"id": n, "name": name, "role": role, "tracks": on}
                             for n, (name, role, on) in enumerate(credits, 1)], **extra}


NUMBERS = [[1, n] for n in range(1, 5)]


def test_discogs_credits_fill_the_same_sections():
    facts = album_facts({"tracks": NUMBERS, "discogs": discogs(
        ("Ada Birk (2)", "Vocals, Guitar [Lead]", ""), ("Nils Orr", "Cello [Guest]", "2, 3"), ("Lena Frost", "Producer", ""),
        ("Ada Birk (2)", "Written-By", ""), ("Jonas Reed", "Mastered By", ""), ("Mira Holt", "Artwork [Cover]", ""),
        ("Otto Lens", "Photography By", ""), ("Ira Low", "Executive-Producer", ""))})
    assert texts(facts, "lineup") == ["Ada Birk – vocals, guitar"]
    assert texts(facts, "guests") == ["Nils Orr – cello (tracks 2, 3)"]
    assert texts(facts, "credits") == ["Written by: Ada Birk", "Produced by: Lena Frost", "Mastered by: Jonas Reed", "Cover art by: Mira Holt"]
    assert texts(facts, "release") == ["Released: 12 March 2004", "© 2004 Quiet Label"]


def test_the_number_discogs_gives_artists_and_labels_of_one_name_is_never_shown():
    """One numbered name in every section, from a release and from one of Discogs' own pages."""
    release = discogs(("Ada Birk (2)", "Vocals", ""), ("Nils Orr (5)", "Cello [Guest]", "2, 3"), ("Lena Frost (12)", "Producer", ""),
                      ("Ada Birk (2)", "Written-By", ""), labels=[{"id": 1, "name": "Quiet Label (3)", "catno": "QL-1"}])
    page = [web("person", "Ada Birk (2)", role="vocals", site="discogs.com"), web("person", "Lena Frost (12)", role="producer", site="www.discogs.com"),
            web("person", "Nils Orr (5)", role="cello", written="Guest cello", site="discogs.com"), web("label", "Quiet Label (3)", site="discogs.com")]
    for facts in (album_facts({"tracks": NUMBERS, "discogs": release}), album_facts({"tracks": NUMBERS, "web": page})):
        assert texts(facts, "lineup") == ["Ada Birk – vocals"]
        assert texts(facts, "guests")[0].startswith("Nils Orr – cello")
        assert "Produced by: Lena Frost" in texts(facts, "credits")
        assert "Quiet Label" in " ".join(texts(facts, "release"))
        shown = " | ".join(text for key in facts for text in texts(facts, key))
        assert not any(number in shown for number in ("(2)", "(5)", "(12)", "(3)")), shown
    # The number that stands after a person's role is the track they are on, and says so.
    on_one = album_facts({"tracks": NUMBERS, "discogs": discogs(("Ada Birk (2)", "Vocals", ""), ("Mick Gold (6)", "Uilleann Pipes", "3"))})
    assert {"name": "Mick Gold", "roles": "uilleann pipes", "on": "track 3"} in [*on_one.get("lineup", []), *on_one.get("guests", [])]
    # Another site's page means what it writes: "Trio (3)" may be the name.
    assert texts(album_facts({"tracks": NUMBERS, "web": [web("person", "Trio (3)", role="vocals")]}), "lineup") == ["Trio (3) – vocals"]


def test_a_discogs_credit_of_single_tracks_needs_an_edition_with_the_files_tracks():
    facts = album_facts({"tracks": NUMBERS[:3], "discogs": discogs(("Nils Orr", "Cello", "2"), ("Ada Birk", "Vocals", ""))})
    assert texts(facts, "lineup") == ["Ada Birk – vocals"]


def web(field, value, *, role=None, url="https://pages.example/a", place=(None, None), confidence="high", written=None,
        site="pages.example"):
    return {"field": field, "value": value, "role": role, "written": written, "url": url, "site": site, "confidence": confidence,
            "disc_number": place[0], "track_number": place[1]}


def test_a_web_page_speaks_where_nobody_else_does():
    facts = album_facts({"tracks": NUMBERS, "web": [
        web("person", "Ada Birk", role="vocals"), web("person", "Ada Birk", role="guitar"),
        web("person", "Lena Frost", role="producer"), web("person", "Nils Orr", role="composer", place=(1, 2)),
        web("label", "Small Hours"), web("catalogue_number", "SH 7"), web("date", "1997-05"), web("person", "Ivo", role="other")]})
    assert texts(facts, "lineup") == ["Ada Birk – vocals, guitar"]
    assert texts(facts, "credits") == ["Music by: Nils Orr (track 2)", "Produced by: Lena Frost"]
    assert texts(facts, "release") == ["Released: May 1997", "© 1997 Small Hours"]


def test_a_page_stored_with_its_own_role_words_is_read_by_the_standard_names():
    facts = album_facts({"tracks": NUMBERS, "web": [
        web("person", "Ada Birk", role="Besteciler"), web("person", "Ada Birk", role="Yazar"),
        web("person", "Lena Frost", role="Mixed and mastered by"), web("person", "Ivo Reed", role="Recorded by"),
        web("person", "Nils Orr", role="Tabla, percussion"), web("person", "Mara Voss", role="Artwork"),
        web("person", "Tomas Vale", role="Liner notes"), web("person", "Uma Lind", role="Co-producer"),
        web("person", "Kai Moss", role="Guest vocals")]})
    assert texts(facts, "lineup") == ["Nils Orr – tabla, percussion"] and "Tomas Vale" not in str(facts) and "Uma Lind" not in str(facts)
    assert texts(facts, "guests") == ["Kai Moss – guest vocals"]
    assert texts(facts, "credits") == ["Music by: Ada Birk", "Written by: Ada Birk", "Engineered by: Ivo Reed", "Mixed by: Lena Frost",
                                       "Mastered by: Lena Frost", "Cover art by: Mara Voss"]


def test_a_guest_is_known_by_the_pages_own_words_beside_the_roles_standard_name():
    facts = album_facts({"tracks": NUMBERS, "web": [
        web("person", "Ada Birk", role="vocals", written="Vocals"), web("person", "Kai Moss", role="vocals", written="Guest vocals"),
        web("person", "Nils Orr", role="drums", written="Session drums"), web("person", "Ivo Reed", role="Vocals, guest"),
        web("person", "Uma Lind", role="Featuring")]})
    assert texts(facts, "lineup") == ["Ada Birk – vocals"]
    assert texts(facts, "guests") == ["Kai Moss – vocals", "Nils Orr – drums", "Ivo Reed – vocals", "Uma Lind"]


def test_a_page_that_may_mean_another_edition_says_nothing_here():
    assert album_facts({"web": [web("label", "Small Hours", confidence="medium")]}) == {}


# --- One source for each section ----------------------------------------------------------------------------------------

def test_the_fuller_source_gives_a_section_and_a_tie_goes_to_musicbrainz_then_discogs():
    one = stored(release_facts(payload([SINGER], [SINGER], [SINGER], [SINGER], labels=())))
    fuller = discogs(("Ada Birk", "Vocals", ""), ("Nils Orr", "Drums", ""))
    facts = album_facts({"tracks": NUMBERS, "musicbrainz": one, "discogs": fuller})
    assert texts(facts, "lineup") == ["Ada Birk – vocals", "Nils Orr – drums"], "Discogs names more"
    assert "Tomas Vale" not in str(facts), "two sources are never mixed in one section"
    same = discogs(("Ada Birk", "Vocals", ""))
    page = [web("person", "Nobody Else", role="vocals")]
    assert texts(album_facts({"tracks": NUMBERS, "musicbrainz": one, "discogs": same, "web": page}), "lineup") == ["Tomas Vale – vocals"]
    assert texts(album_facts({"tracks": NUMBERS, "discogs": same, "web": page}), "lineup") == ["Ada Birk – vocals"]


def test_lineup_and_guests_are_one_sources_word():
    read = stored(release_facts(payload([CELLO], [], [], [], labels=())))
    facts = album_facts({"tracks": NUMBERS, "musicbrainz": read, "discogs": discogs(("Yusuf Arden", "Cello", ""), ("Ada Birk", "Vocals", ""))})
    assert texts(facts, "lineup") == ["Ada Birk – vocals", "Yusuf Arden – cello"] and "guests" not in facts


def test_two_web_pages_are_two_sources():
    facts = album_facts({"web": [web("person", "Ada Birk", role="vocals"),
                                 web("person", "Nils Orr", role="drums", url="https://pages.example/b"),
                                 web("person", "Ivo Reed", role="bass", url="https://pages.example/b")]})
    assert texts(facts, "lineup") == ["Ivo Reed – bass", "Nils Orr – drums"]


# --- Did you know -------------------------------------------------------------------------------------------------------

def test_a_note_keeps_its_page_and_our_own_remark_about_a_page_is_no_trivia():
    note = web("note", "The bell was recorded in the harbour.", confidence="low")
    remark = web("note", "This page needs an update: it leaves out the accents of “É”.")
    assert album_facts({"web": [note, remark]}) == {"did_you_know": [
        {"text": "The bell was recorded in the harbour.", "provider": "web", "url": "https://pages.example/a", "name": "pages.example"}]}


def test_the_order_holds_for_every_mix_of_missing_sections():
    parts = {
        "lineup": {"web": [web("person", "Ada Birk", role="vocals")]}, "guests": {"musicbrainz": stored(
            release_facts(payload([CELLO], labels=())), date=None, country=None, formats=())},
        "credits": {"web": [web("person", "Lena Frost", role="producer")]},
        "release": {"web": [web("label", "Small Hours")]}, "did_you_know": {"web": [web("note", "A fact.", confidence="low")]}}
    assert FACT_ORDER == tuple(parts)
    for wanted in itertools.chain.from_iterable(itertools.combinations(parts, n) for n in range(6)):
        if {"lineup", "guests"} <= set(wanted):
            continue  # Those two come from one source: the test above.
        given = {"web": [row for key in wanted for row in parts[key].get("web", [])],
                 "musicbrainz": parts["guests"]["musicbrainz"] if "guests" in wanted else None}
        facts = album_facts(given)
        assert tuple(facts) == wanted
        assert "unknown" not in str(facts).lower()


# --- Stored with the release read ---------------------------------------------------------------------------------------

class Statements:
    def __init__(self, rows=()):
        self.sent, self.rows = [], list(rows)

    def execute(self, sql, params=None, **_how):
        self.sent.append((" ".join(sql.split()), params))
        return self

    def fetchall(self):
        return self.rows

    def fetchone(self):
        return self.rows[0] if self.rows else None


def test_the_background_release_read_brings_the_facts_in_its_one_request():
    from music_app.services.musicbrainz_client import MusicBrainzClient
    from music_app.services.musicbrainz_recordings_client import lookup_release_recordings
    asked = []
    client = MusicBrainzClient(base_url="https://musicbrainz.example/ws/2", user_agent="Test")
    client.get_json = lambda url, _agent: (asked.append(url) or FULL, {"status": "network"})
    answer = lookup_release_recordings(client, mbid(1))
    assert len(asked) == 1 and all(part in asked[0] for part in ("labels", "label-rels", "place-rels", "artist-rels"))
    assert answer["facts"] == release_facts(FULL)


def test_a_release_read_keeps_its_facts_and_a_recording_read_alone_has_none():
    from datetime import datetime, timezone
    from music_app.services.track_identity_postgres import _store_found
    now = datetime(2026, 12, 25, tzinfo=timezone.utc)
    connection = Statements()
    _store_found(connection, {"release_mbid": mbid(1), "tracks": [], "facts": release_facts(FULL)}, now)
    kept = [params for sql, params in connection.sent if "insert into integration.musicbrainz_release_facts" in sql]
    assert len(kept) == 1 and kept[0]["release"] == mbid(1) and "Millpond Studio, Bergen" in kept[0]["places"]
    connection = Statements()
    _store_found(connection, {"recordings": []}, now)
    assert not [sql for sql, _params in connection.sent if "release_facts" in sql]


def test_a_release_read_before_its_facts_were_kept_is_read_again():
    from contextlib import nullcontext
    from datetime import datetime, timezone
    from music_app.services import track_identity_postgres as postgres
    connection = Statements([{"state": "release", "release_mbid": mbid(1), "track_pairing": []}])
    repository = postgres.TrackIdentityPostgresRepository({"ALBUM_HAVEN_APP_DATABASE_URL": "x"}, connect=lambda _url: nullcontext(connection))
    repository.load_album(1, now=datetime(2026, 12, 25, tzinfo=timezone.utc))
    fresh = next(sql for sql, _params in connection.sent if "as fresh" in sql)
    assert "join integration.musicbrainz_release_facts" in fresh and "facts_version >=" in fresh


def test_album_details_reads_the_facts_in_its_one_statement():
    from music_app.services import library_browse_postgres as browse
    connection = Statements([{"facts": '{"web": []}'}])
    assert browse._album_musicbrainz_detail(connection, 7)["facts"] == {"web": []}
    assert len(connection.sent) == 1 and "integration.musicbrainz_release_facts" in connection.sent[0][0]
