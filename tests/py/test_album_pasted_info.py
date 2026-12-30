"""Text the library owner pastes of a page the app cannot open: a track list, the page's copied text, or its source."""
from __future__ import annotations

import json

import pytest

from music_app.services.album_pasted_info import read_paste
from music_app.services.music_site_pages import written_day
from music_app.services.music_sites import album_address

URL = "https://www.metal-archives.com/albums/The_Lantern_Choir/Amber_Cedar/90001"
SONGS = [("Amber Morning", "3:21"), ("Cedar Road", "3:05"), ("Lantern Song", "4:02"), ("Winter Harbour", "5:30")]


def _titles(paste):
    return [(track["disc"], track["title"], track["length"]) for track in paste.tracks]


def test_a_numbered_list_with_lengths_is_read_with_its_cyrillic_titles():
    paste = read_paste(URL, "1. Янтарное утро 3:21\n2. Кедровая дорога 3:05\n3. Песня фонаря 4:02\n")

    assert _titles(paste) == [(1, "Янтарное утро", 201_000), (1, "Кедровая дорога", 185_000), (1, "Песня фонаря", 242_000)]
    assert not paste.unsure and not paste.has_facts


def test_two_discs_are_told_apart_by_their_headings():
    paste = read_paste(URL, "Disc 1\n1. Amber Morning - 3:21\n2. Cedar Road - 3:05\nDisc 2\n1. Lantern Song - 4:02\n2. Winter Harbour - 1:05:30\n")

    assert _titles(paste) == [(1, "Amber Morning", 201_000), (1, "Cedar Road", 185_000), (2, "Lantern Song", 242_000),
                              (2, "Winter Harbour", 3_930_000)]


@pytest.mark.parametrize("pasted", ["01 - Amber Morning\n02 - Cedar Road\n03 - Lantern Song\n",
                                    "1. Amber Morning 3:21\n2. Cedar Road\n3. Lantern Song 4:02\n"])
def test_a_list_with_lengths_missing_is_still_a_list(pasted):
    paste = read_paste(URL, pasted)

    assert [title for _disc, title, _length in _titles(paste)] == ["Amber Morning", "Cedar Road", "Lantern Song"]
    assert _titles(paste)[1][2] is None and not paste.guessed


def test_plain_lines_alone_are_taken_as_a_list_and_marked_as_a_guess():
    paste = read_paste(URL, "Amber Morning\nCedar Road 3:05\nLantern Song\n")

    assert _titles(paste) == [(1, "Amber Morning", None), (1, "Cedar Road", 185_000), (1, "Lantern Song", None)] and paste.guessed


def test_lineup_label_number_year_and_genres_are_read_without_any_track_list():
    paste = read_paste(URL, "\n".join([
        "Line-up:", "Мария Ветрова - вокал, гитара", "Jon Alder – Drums", "Old Friend - everything else", "",
        "Label: Lantern Records", "Catalog ID:\tLC 004", "Release date: March 3rd, 1998", "Genre: folk rock, chamber folk"]))

    assert paste.tracks == () and not paste.unsure
    assert [(person["name"], person["written"]) for person in paste.lineup] == [
        ("Мария Ветрова", "вокал, гитара"), ("Jon Alder", "Drums"), ("Old Friend", "everything else")]
    assert (paste.label, paste.catalogue_number, paste.date, paste.genres) == ("Lantern Records", "LC 004", "1998-03-03", ("folk rock", "chamber folk"))


def test_text_with_nothing_of_an_album_gives_nothing_and_is_not_sent_on():
    paste = read_paste(URL, "We played there last summer and the weather was fine. " * 5 + "\nSee you next year, everybody!")

    assert paste.tracks == () and not paste.has_facts and not paste.unsure


def test_a_person_needs_an_instrument_outside_a_lineup():
    paste = read_paste(URL, "The Lantern Choir - Amber Cedar\nJon Alder - drums, percussion\nLabel: Lantern Records")

    assert [person["name"] for person in paste.lineup] == ["Jon Alder"]


def test_the_copied_text_of_a_whole_page_gives_its_list_and_passes_over_what_surrounds_it():
    page = "\n".join([
        "Home", "Bands", "Log in", "Advertisement: 2 for 1 on all shirts", "The Lantern Choir", "Amber Cedar",
        "Type:\tFull-length", "Release date:\tMarch 3rd, 1998", "Catalog ID:\tLC 004", "Label:\tLantern Records", "Format:\tCD",
        *(f"{number}.\t{title}\t0{length}\tShow lyrics" for number, (title, length) in enumerate(SONGS, 1)),
        "14:58", "Band members", "Jon Alder\tDrums", "Mary Winter\tVocals, Guitars",
        "Comments", "1. Great record, the best they made in all those years and worth every minute of it, believe me, friends.",
        "Privacy policy", "Contact"])
    paste = read_paste(URL, page)

    assert [(title, length) for _disc, title, length in _titles(paste)] == [
        ("Amber Morning", 201_000), ("Cedar Road", 185_000), ("Lantern Song", 242_000), ("Winter Harbour", 330_000)]
    assert (paste.label, paste.catalogue_number, paste.date) == ("Lantern Records", "LC 004", "1998-03-03")
    assert [person["name"] for person in paste.lineup] == ["Jon Alder", "Mary Winter"]


def test_text_with_two_lists_is_left_to_claude():
    paste = read_paste(URL, "1. Amber Morning\n2. Cedar Road\nAlso available:\n1. Other Song\n2. Another Song\n")

    assert paste.tracks == () and paste.unsure


def source(title="Amber Cedar", band="The Lantern Choir", songs=SONGS):
    """An invented page with the structure of a Metal Archives album page."""
    rows = "".join(f'<tr class="{"even" if number % 2 else "odd"}"><td width="20"><a name="{number}" class="anchor"> </a>{number}.</td>'
                   f'<td class="wrapWords">{name}</td><td align="right">0{length}</td><td nowrap="nowrap">&nbsp;<a href="#">Show lyrics</a></td></tr>'
                   f'<tr class="displayNone"><td colspan="4">(loading lyrics...)</td></tr>' for number, (name, length) in enumerate(songs, 1))
    members = '<tr class="lineupRow"><td width="120"><a href="/artists/x/1" class="bold">Jon Alder</a></td><td>Drums</td></tr>' \
              '<tr class="lineupRow"><td><a href="/artists/y/2" class="bold">Mary Winter</a></td><td>Vocals, Guitars</td></tr>'
    return f"""<!DOCTYPE html><html><head><title>{band} - {title}</title><script>var evil = "1. Fake Track 9:99";</script>
      <style>.x {{ color: red }}</style></head><body><div id="header"><ul><li><a href="/">Home</a></li><li>Bands</li></ul></div>
      <div id="album_info"><h1 class="album_name"><a href="#">{title}</a></h1><h2 class="band_name"><a href="#">{band}</a></h2>
      <dl class="float_left"><dt>Type:</dt><dd>Full-length</dd><dt>Release date:</dt><dd>March 3rd, 1998</dd><dt>Catalog ID:</dt><dd>LC 004</dd></dl>
      <dl class="float_right"><dt>Label:</dt><dd><a href="/labels/l/3">Lantern Records</a></dd><dt>Format:</dt><dd>CD</dd></dl></div>
      <table class="display table_lyrics" cellpadding="0"><tbody>{rows}
      <tr><td colspan="2"></td><td align="right"><strong>15:58</strong></td><td></td></tr></tbody></table>
      <div id="album_members_lineup"><table class="display lineupTable">{members}</table></div>
      <div id="album_all_members_lineup"><table class="display lineupTable">{members}</table></div>
      <div id="footer">Privacy policy <img src="x" onerror="alert(1)"></div></body></html>"""


def test_a_sites_source_is_read_by_its_layout_and_nothing_of_its_scripts():
    paste = read_paste(URL, source())

    assert (paste.title, paste.artist) == ("Amber Cedar", "The Lantern Choir")
    assert [(title, length) for _disc, title, length in _titles(paste)] == [
        ("Amber Morning", 201_000), ("Cedar Road", 185_000), ("Lantern Song", 242_000), ("Winter Harbour", 330_000)]
    assert [(person["name"], person["role"]) for person in paste.lineup] == [("Jon Alder", "Drums"), ("Mary Winter", "Vocals, Guitars")]
    assert (paste.label, paste.catalogue_number, paste.date) == ("Lantern Records", "LC 004", "1998-03-03")
    assert "Fake Track" not in paste.text and "alert" not in paste.text and "color" not in paste.text and "<" not in paste.text


def test_source_of_a_site_without_a_reader_is_read_as_its_text():
    html = "<html><body><div>Menu</div><table>" + "".join(
        f"<tr><td>{number}.</td><td>{name}</td><td>{length}</td></tr>" for number, (name, length) in enumerate(SONGS, 1)
    ) + "</table><p>Label: Lantern Records</p><div>Footer</div></body></html>"
    paste = read_paste("https://lanterns.example/amber-cedar", html)

    assert [title for _disc, title, _length in _titles(paste)] == [name for name, _length in SONGS] and paste.label == "Lantern Records"


@pytest.mark.parametrize(("written", "day"), [("March 3rd, 1998", "1998-03-03"), ("3 March 1998", "1998-03-03"), ("1998", "1998"),
                                               ("1998-03", "1998-03"), ("November 1998", "1998-11"), ("30 ноября 1998 года", "1998-11-30"), ("5 мая 1998", "1998-05-05"), ("soon", None)])
def test_a_date_is_read_as_pages_write_it(written, day):
    assert written_day(written) == day


@pytest.mark.parametrize(("url", "names"), [
    (URL, ("The Lantern Choir", "Amber Cedar")),
    ("https://www.metal-archives.com/albums/%D0%A5%D0%BE%D1%80/%D0%AF%D0%BD%D1%82%D0%B0%D1%80%D1%8C/7", ("Хор", "Янтарь")),
    ("https://rateyourmusic.com/release/album/the-lantern-choir/amber-cedar/", ("the lantern choir", "amber cedar")),
    ("https://www.metal-archives.com/bands/The_Lantern_Choir/55", None), ("https://rateyourmusic.com/artist/the-lantern-choir", None),
    ("https://lanterns.example/albums/a/b/1", None)])
def test_the_address_of_one_album_on_a_site_that_refuses_programs_names_its_artist_and_album(url, names):
    assert album_address(url) == names


# --- What a page's source says for programs -----------------------------------------------------------------------------

PAGE = "https://lanterns.example/album/amber-cedar"


def _album_data(songs=SONGS, **changes):
    return {"@context": "https://schema.org", "@type": "MusicAlbum", "@id": PAGE, "name": "Amber Cedar", "byArtist": {"@type": "MusicGroup", "name": "The Lantern Choir"},
            "datePublished": "03 Mar 1998 00:00:00 GMT", "genre": ["folk rock", "https://lanterns.example/genre/folk"],
            "albumRelease": [{"@type": ["MusicRelease", "Product"], "recordLabel": {"name": "Lantern Records"}, "catalogNumber": "LC 004"}],
            "track": {"@type": "ItemList", "itemListElement": [
                {"@type": "ListItem", "position": number, "item": {"@type": "MusicRecording", "name": name, "duration": f"PT{length.split(':')[0]}M{length.split(':')[1]}S"}}
                for number, (name, length) in enumerate(songs, 1)]}, **changes}


def _with_data(*data, body="<div>Menu</div><p>Switch on scripts</p><p>About us</p>", head=""):
    scripts = "".join(f'<script type="application/ld+json">{json.dumps(item)}</script>' for item in data)
    return f"<!DOCTYPE html><html><head><title>x</title>{head}{scripts}</head><body>{body}</body></html>"


@pytest.mark.parametrize("data", [
    _album_data(), [{"@type": "WebSite", "name": "Lanterns"}, _album_data()], {"@graph": [{"@type": "WebPage", "mainEntity": _album_data()}]},
    {**_album_data(), "albumRelease": None, "@type": "MusicRelease", "recordLabel": "Lantern Records", "catalogNumber": "LC 004", "byArtist": None,
     "releaseOf": {"@type": "MusicAlbum", "name": "Amber Cedar", "byArtist": [{"name": "The Lantern Choir"}]}}])
def test_the_structured_data_of_a_source_gives_the_album_where_its_text_has_nothing(data):
    paste = read_paste(PAGE, _with_data(data))

    assert _titles(paste) == [(1, "Amber Morning", 201_000), (1, "Cedar Road", 185_000), (1, "Lantern Song", 242_000), (1, "Winter Harbour", 330_000)]
    assert (paste.title, paste.artist, paste.label, paste.catalogue_number, paste.date) == ("Amber Cedar", "The Lantern Choir", "Lantern Records", "LC 004", "1998-03-03")
    assert paste.genres == ("folk rock",) and not paste.unsure and not paste.guessed
    # What the page says for programs is part of the text every value is held against.
    assert "Winter Harbour" in paste.text and "Label: Lantern Records" in paste.text and "schema.org" not in paste.text


def test_the_page_s_text_adds_what_its_structured_data_lacks():
    songs = "".join(f"<li>{number}. {name} {length}</li>" for number, (name, length) in enumerate(SONGS, 1))
    data = _album_data(albumRelease=None, track=[{"@type": "MusicRecording", "name": name} for name, _length in SONGS])
    paste = read_paste(PAGE, _with_data(data, body=f"<ul>{songs}</ul><p>Catalogue number: LC 004</p><p>Jon Alder - drums</p>"))

    assert [length for _disc, _title, length in _titles(paste)] == [201_000, 185_000, 242_000, 330_000]
    assert (paste.title, paste.catalogue_number, paste.lineup[0]["name"]) == ("Amber Cedar", "LC 004", "Jon Alder")


def test_of_several_albums_in_a_source_only_the_one_of_its_address_is_taken():
    other = _album_data([("Else", "1:00"), ("Other", "2:00")], **{"@id": "https://lanterns.example/album/other", "name": "Other"})

    assert read_paste(PAGE + "/", _with_data(other, _album_data())).title == "Amber Cedar"
    assert read_paste("https://lanterns.example/shop", _with_data(other, _album_data())).title is None


@pytest.mark.parametrize("script", ["{broken", "[" * 100_000, '"text"', '{"@type": "MusicAlbum", "name": 5, "track": 7, "byArtist": [3]}', '{"@type": null}'], ids=["broken", "deep", "text", "odd", "no-type"])
def test_structured_data_that_is_none_is_passed_over(script):
    paste = read_paste(PAGE, _with_data(head=f'<script type="application/ld+json">{script}</script>', body="<p>1. Amber Morning 3:21</p><p>2. Cedar Road 3:05</p>"))

    assert len(paste.tracks) == 2


@pytest.mark.parametrize(("kind", "title", "names"), [
    ("album", "Amber Cedar, by The Lantern Choir", ("Amber Cedar", "The Lantern Choir")),
    ("music.album", "Stand by Cedar by The Lantern Choir on Apple Music", ("Stand by Cedar", "The Lantern Choir")),
    ("music.album", "Stand by Cedar", ("Stand by Cedar", None)), ("website", "Lanterns &amp; more", (None, None))])
def test_open_graph_names_the_album_and_its_day(kind, title, names):
    head = f'<meta property="og:type" content="{kind}"><meta content="{title}" property="og:title"/><meta property="music:release_date" content="1998-03-03T00:00:00.000Z">'
    paste = read_paste(PAGE, _with_data(head=head))

    assert (paste.title, paste.artist) == names and paste.date == ("1998-03-03" if names[0] else None)


# --- More shapes of a copied page ---------------------------------------------------------------------------------------


def test_a_list_whose_numbers_titles_and_lengths_stand_on_lines_of_their_own_is_read_through_its_lyrics():
    lyrics = "\nlyrics\nbuy track\nWe walked the road, the two of us\n12 lanterns on the wall\nand sang\n"
    paste = read_paste(URL, "Home\n" + "".join(f"{number}.\n{name}\n0{length}{lyrics}" for number, (name, length) in enumerate(SONGS, 1)) + "Share")

    assert [(title, length) for _disc, title, length in _titles(paste)] == [
        ("Amber Morning", 201_000), ("Cedar Road", 185_000), ("Lantern Song", 242_000), ("Winter Harbour", 330_000)]


@pytest.mark.parametrize(("first", "second", "discs"), [
    ("Side A", "Side B", [1, 1, 1, 1]), ("Сторона 1", "Сторона 2", [1, 1, 1, 1]), ("Disc One", "Disc Two\nTracklist", [1, 1, 2, 2]),
    ("CD1: The Morning", "CD2: The Evening", [1, 1, 2, 2]), ("Диск 1", "Диск 2", [1, 1, 2, 2])])
def test_sides_and_discs_in_words_belong_to_one_list(first, second, discs):
    paste = read_paste(URL, f"{first}\n1. Amber Morning\n2. Cedar Road\n{second}\n1. Lantern Song\n2. Winter Harbour\n")

    assert [(disc, title) for disc, title, _length in _titles(paste)] == list(zip(discs, [name for name, _length in SONGS]))


def test_lists_that_are_not_one_are_all_given_for_the_album_to_choose_from():
    paste = read_paste(URL, "1. Amber Morning\n2. Cedar Road\nAlso available:\n1. Other Song\n2. Another Song\n")

    assert paste.tracks == () and [[track["title"] for track in tracks] for tracks in paste.lists] == [
        ["Amber Morning", "Cedar Road"], ["Other Song", "Another Song"]]


def test_a_numbered_list_without_lengths_within_a_long_page_is_a_guess():
    contents = "1 History\n2 Style\n3 Notes\n"
    assert read_paste(URL, contents + "A line about the choir.\n" * 9).guessed and not read_paste(URL, contents).guessed


def test_the_box_of_a_wiki_page_gives_its_label_and_day_before_any_other_date():
    paste = read_paste(URL, "Released\nMarch 3, 1998 (1998-03-03)\nGenre\nfolk rock\nLabel\nLantern Records\nProducer\nX\nSingles\nReleased: July 2, 1998\n")
    assert (paste.label, paste.date, paste.genres) == ("Lantern Records", "1998-03-03", ("folk rock",))

    menu = read_paste(URL, "Artists\nGenres\nLabels\nYear\nShop\n")
    assert not menu.has_facts


def test_a_role_before_the_name_and_russian_roles_are_read():
    paste = read_paste(URL, "\n".join([
        "Produced and mixed by Jon Alder", "Mastered by: Mary Winter", "Vocals: Mary Winter, Ida Holt", "Иван Лесной - бас-гитара", "Гитара: Пётр Ветров",
        "Recorded by the sea in winter", "Cover: hard paper", "All rights reserved by Lantern Records", "Photo: a harbour"]))

    assert [(person["name"], person["role"]) for person in paste.lineup] == [
        ("Jon Alder", "Produced and mixed"), ("Mary Winter", "Mastered"), ("Mary Winter", "Vocals"), ("Ida Holt", "Vocals"),
        ("Иван Лесной", "бас-гитара"), ("Пётр Ветров", "Гитара")]


def test_what_follows_a_list_of_people_on_a_page_is_nobody():
    paste = read_paste(URL, "\n".join([
        "Credits", "Jon Alder - drums", "Old Friend - everything else", "Recorded: Harbour House, Norway", "You may also like", "Winter Glass (Deluxe Edition)",
        "supported by 12 fans who also own “Winter Glass (Volume Two)”", "Glass - Original Soundtrack", "Writer: Ida Holt - Composers: Jon Alder"]))

    assert [(person["name"], person["role"]) for person in paste.lineup] == [("Jon Alder", "drums"), ("Old Friend", "everything else"), ("Ida Holt", "Writer")]


def test_a_box_ends_where_its_lines_stop_and_its_values_are_ones():
    far = "\n".join(["Label", "5.3", "Catalogue", "Canada", *["A line about the choir."] * 40, "Genre", "folk rock[2]", "Label", "Lantern Records[11]"])
    paste = read_paste(URL, far)

    assert (paste.label, paste.catalogue_number, paste.genres) == ("Lantern Records", None, ("folk rock",))


def test_a_song_line_that_starts_with_a_number_does_not_end_the_list():
    paste = read_paste(URL, "\n".join([
        "1.", "Winter Harbour", "3:10", "lyrics", "1 light on the water", "7 bells and 2 ropes", "2.", "Low Bridge", "4:05", "9. of November", "3.", "Last Boat", "2:50"]))

    assert [(track["title"], track["length"]) for track in paste.tracks] == [("Winter Harbour", 190000), ("Low Bridge", 245000), ("Last Boat", 170000)]


def test_a_bracket_at_the_end_belongs_to_the_title_and_the_role():
    paste = read_paste(URL, "\n".join(["1. Low Bridge (live)", "2. Winter Harbour (radio edit) (3:10)", "3. Last Boat [4:00]", "", "Credits", "Jon Alder - drums (tracks 1, 2)", "Mary Winter (voice)"]))

    assert [track["title"] for track in paste.tracks] == ["Low Bridge (live)", "Winter Harbour (radio edit)", "Last Boat"]
    assert [person["role"] for person in paste.lineup] == ["drums (tracks 1, 2)", "voice"]
