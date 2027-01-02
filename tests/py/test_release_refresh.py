"""The release feeds' reading rules: which albums are kept, their genre, one identity per album, shop editions."""
from __future__ import annotations

import json
import logging
from datetime import date
from email.message import EmailMessage

import pytest

from music_app.services import release_calendars, release_near_artists, release_refresh, release_review_archives
from music_app.services.release_catalog import GENRES
from music_app.services.release_feeds import FEEDS, read_posts
from music_app.services.release_announcements import announced_album
from music_app.services.release_identity import release_identity_key
from music_app.services.release_album_facts import is_live_release, release_tracks
from music_app.services.release_mentions import Post, candidate_titles, mentioned_albums, names_artist
from music_app.services.release_newsletters import SENDERS, Mail, newsletter_mailbox, parse_mail, read_new_mail

TODAY = date(2026, 12, 26)


class _NoNearArtists:
    def near(self, _names): return set()
    def mark_listed(self): return 0


class _SettledCatalog:
    """The later steps have nothing to do: archives read, ratings, album pages and covers known."""
    def archive_states(self): return {name: {"last_page_reached": True} for name in release_review_archives.ARCHIVES}
    def reviews_to_check(self, _sources, _limit): return []
    def reviews_to_estimate(self, _sources, _limit, _never=()): return []
    def add_page_rows(self): return 0
    def remove_finished_wants(self): return 0
    def hide_doubles(self): return 0
    def listed_keys(self, keys): return set(keys)
    near_artists = _NoNearArtists()


def _release(group: str, artist: str, name: str, day: str, **changes) -> dict:
    return {
        "artist_credit_name": artist, "artist_mbids": [f"artist-{artist}"], "caa_id": 7, "caa_release_mbid": f"rel-{group}",
        "release_date": day, "release_group_mbid": group, "release_group_primary_type": "Album",
        "release_mbid": f"rel-{group}", "release_name": name, "release_tags": [], **changes,
    }


def _fetch(releases, listeners, tags):
    def fetch(url, body=None):
        if "fresh-releases" in url:
            return {"payload": {"releases": releases}}
        if url.endswith("/popularity/artist"):
            return [{"artist_mbid": mbid, "total_user_count": listeners.get(mbid, 0)} for mbid in body["artist_mbids"]]
        return [
            {"artist_mbid": mbid, "tag": {"artist": [{"tag": tag, "count": 9 - index} for index, tag in enumerate(tags.get(mbid, []))]}}
            for mbid in url.split("artist_mbids=")[1].split(",")
        ]
    return fetch


def test_same_album_from_two_feeds_has_one_identity_and_different_albums_do_not():
    assert release_identity_key("Pain of Salvation", "The Deep End") == release_identity_key(
        "Pain Of Salvation", "THE DEEP END (Gatefold black 2LP)")
    assert release_identity_key("Sigur Rós", "Ágætis byrjun") == release_identity_key("Sigur Ros", "Agaetis byrjun")
    assert release_identity_key("The Doors", "The Doors (60th Anniversary)") == release_identity_key("Doors", "The Doors")
    assert release_identity_key("Haken", "Fauna") != release_identity_key("Haken", "Affinity")
    assert release_identity_key("John Maus", "Mausoleum 1") != release_identity_key("John Maus", "Mausoleum 2")


def test_listenbrainz_keeps_albums_and_eps_with_a_wanted_genre_only():
    """Of artists near the library; who is not near needs a source that names the album (owner, 2027-01-01)."""
    releases = [
        _release("g1", "Airbag", "While Evading Attackers", "2027-01-15"),
        _release("g2", "Known", "Out Now", "2026-12-01"),
        _release("g3", "Obscure", "Out Now Too", "2026-12-01"),
        _release("g4", "Airbag", "A Single", "2027-01-20", release_group_primary_type="Single"),
        _release("g5", "Airbag", "Live Thing", "2027-01-21", release_group_secondary_type="Live"),
        _release("g6", "Rapper", "Bars", "2027-01-22"),
        _release("g7", "Airbag", "Live in Oslo", "2027-01-23"),
        _release("g8", "Various Artists", "Sampler", "2027-01-24"),
        _release("g9", "Month Only", "Later", "2027-02", caa_id=None),
    ]
    listeners = {}
    tags = {"artist-Airbag": ["progressive rock"], "artist-Known": ["heavy metal"], "artist-Obscure": ["rock"],
            "artist-Rapper": ["hip hop", "rock"], "artist-Month Only": ["afrobeat"]}
    asked = []
    def near(names):
        asked.append(set(names))
        return asked[-1] - {"Obscure"}
    result = {row["title"]: row for row in release_refresh.listenbrainz_releases(_fetch(releases, listeners, tags), TODAY, near=near)}
    assert len(asked) == 1, "the library is asked once for all artists"
    assert set(result) == {"While Evading Attackers", "Out Now", "Later"}
    upcoming = result["While Evading Attackers"]
    assert (upcoming["genre"], upcoming["release_date"], upcoming["date_precision"]) == ("Prog", date(2027, 1, 15), "day")
    assert upcoming["cover_url"] == "https://coverartarchive.org/release/rel-g1/7.jpg"
    assert result["Out Now"]["genre"] == "Metal"
    assert (result["Later"]["genre"], result["Later"]["date_precision"], result["Later"]["cover_url"]) == ("World", "month", "")


def test_a_studio_album_with_live_bonus_tracks_is_not_live_but_a_concert_is():
    studio = [{"title": f"Song {n}"} for n in range(8)] + [{"title": "Song 1 (live)"}, {"title": "Song 2 (Live in Oslo)"}]
    concert = [{"title": f"Song {n} (live)"} for n in range(6)] + [{"title": "Intro"}]
    assert is_live_release(studio) is False
    assert is_live_release(concert) is True
    assert is_live_release([]) is False


def test_release_details_reads_tracks_lengths_and_label():
    tracks, label = release_tracks({
        "label-info": [{"label": None}, {"label": {"name": "Karisma"}}],
        "media": [{"position": 1, "tracks": [{"position": 1, "title": "One", "length": 61500},
                                             {"position": 2, "title": "Two", "recording": {"length": 120000}}]},
                  {"position": 2, "tracks": [{"position": 1, "title": "Three", "length": None}]}],
    })
    assert label == "Karisma"
    assert tracks == [
        {"disc": 1, "position": 1, "title": "One", "length_seconds": 62},
        {"disc": 1, "position": 2, "title": "Two", "length_seconds": 120},
        {"disc": 2, "position": 1, "title": "Three", "length_seconds": None},
    ]


def test_shop_products_become_editions_of_one_album_and_merchandise_is_left_out():
    shop = {"shop": "InsideOut", "base": "https://shop.example"}
    product = lambda title, kind, handle, **more: {  # noqa: E731
        "title": title, "product_type": kind, "handle": handle, "vendor": "V", "published_at": "2026-12-01T10:00:00+01:00",
        "tags": [], "images": [{"src": "https://cdn.example/a.jpg"}], "body_html": "<p>Out on January 30, 2027.</p>", **more,
    }
    links = release_refresh.shopify_links(shop, {"products": [
        product("Pain Of Salvation - THE DEEP END (Gatefold black 2LP)", "Vinyl", "deep-end-2lp", tags=["Pre-Order"]),
        product("Pain Of Salvation - The Deep End (Ltd. CD Digipak)", "CD", "deep-end-cd"),
        product("Pain Of Salvation - The Deep End T-Shirt", "Shirt", "deep-end-shirt"),
        product("Old Band - Old Album (CD)", "CD", "old", published_at="2026-01-01T10:00:00+01:00"),
    ]}, TODAY)
    assert [link["url"] for link in links] == ["https://shop.example/products/deep-end-2lp", "https://shop.example/products/deep-end-cd"]
    assert links[0]["identity_key"] == links[1]["identity_key"] == release_identity_key("Pain of Salvation", "The Deep End")
    assert links[0]["edition_key"] != links[1]["edition_key"]
    assert (links[0]["format"], links[0]["preorder"], links[0]["release_date"]) == ("2LP", True, date(2027, 1, 30))
    assert (links[1]["format"], links[1]["preorder"], links[1]["listed_date"]) == ("CD", False, date(2026, 12, 1))


def test_a_wanted_post_keeps_a_little_known_album_and_lends_its_genre_but_not_past_an_excluded_tag():
    releases = [
        _release("g1", "Nahawa Demo", "Sahel Morning", "2026-12-01"),
        _release("g2", "Nahawa Demo", "Another Record", "2026-12-01"),
        _release("g3", "Rapper Demo", "Loud Bars", "2026-12-01"),
        _release("g4", "Low", "Low", "2026-12-01"),
    ]
    posts = [Post("Feed", "New music: Nahawa Demo returns with 'Sahel Morning', out now. Rapper Demo: Loud Bars. A low week.", "World")]
    result = release_refresh.listenbrainz_releases(_fetch(releases, {}, {"artist-Rapper Demo": ["hip hop"]}), TODAY, posts)
    assert [(row["title"], row["genre"]) for row in result] == [("Sahel Morning", "World")]


def test_feed_posts_read_rss_and_atom_and_refuse_a_document_type():
    feed = {"name": "Feed", "genre": "World", "url": "https://feed.example/"}
    rss = ('<?xml version="1.0"?><rss xmlns:c="http://purl.org/rss/1.0/modules/content/"><channel><title>Site</title><item>'
           "<title>Band &amp; Co</title><c:encoded>&lt;p&gt;Album&lt;/p&gt;&lt;script&gt;x&lt;/script&gt;</c:encoded></item></channel></rss>")
    atom = '<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>One</title><content>Two</content></entry></feed>'
    assert [(post.text, post.genre) for post in read_posts(feed, rss, TODAY)[0]] == [("Band & Co\nAlbum", "World")]
    assert [post.text for post in read_posts(feed, atom, TODAY)[0]] == ["One\nTwo"]
    with pytest.raises(ValueError):
        read_posts(feed, '<!DOCTYPE x [<!ENTITY a "b">]><rss/>', TODAY)


def _mail(sender: str, body: str, *, subject: str = "News", kind: str = "html", mailing_list: bool = False) -> bytes:
    message = EmailMessage()
    if mailing_list:
        message["List-Unsubscribe"] = "<https://list.example/leave>"
    message["From"], message["Subject"] = sender, subject
    message["Date"] = "Fri, 25 Dec 2026 10:00:00 +0000"
    message.set_content(body, subtype=kind)
    return message.as_bytes()


def test_a_mail_that_is_no_newsletter_is_not_read_and_a_newsletter_names_its_titles():
    assert parse_mail(_mail("Shop <news@thebandwagonusa.com.evil.example>", "x"), "one") is None
    mail = parse_mail(_mail(
        "The Band Wagon USA <rita@thebandwagonusa.com>",
        "<style>b{}</style><p>Northlight - Harbour of Glass (CD, LP)</p><p>It follows \u2018Old Rope\u2019.</p><p>January 16 Release</p>"), "one")
    assert mail.post.genre == "Prog"
    assert candidate_titles(mail.post.text) == ["Old Rope", "Harbour of Glass"]


def test_any_newsletter_about_music_is_read_and_another_names_nothing():
    """Owner (2026-12-27): the app finds the music newsletters itself; nobody lists the senders."""
    body = '<p>New metal album: Northlight - Harbour of Glass (2LP)</p><p>More metal and one rock record.</p>'
    mail = parse_mail(_mail("Some Unknown Label <hi@label.example>", body, mailing_list=True), "one")
    assert (mail.sender, mail.post.genre, mail.post.artist) == ("Some Unknown Label", "Metal", "")
    assert candidate_titles(mail.post.text) == ["Harbour of Glass"]
    # Recorded as read, but nothing of it is asked of MusicBrainz.
    other = parse_mail(_mail("Shoes <hi@shoes.example>", '<p>Winter sale: "Popular Boots" are progressing</p>', mailing_list=True), "one")
    assert other.post.text == "" and candidate_titles(other.post.text) == []
    assert parse_mail(_mail("A friend <friend@example.test>", 'Listen to the album "Harbour of Glass"'), "one") is None


def test_every_newsletter_has_a_genre_for_albums_musicbrainz_has_not_tagged():
    # Without one, a new album by an untagged artist is dropped.
    assert all(genre in GENRES for _name, genre, _artist in SENDERS.values())


def test_everyday_words_are_an_album_only_when_written_as_names_side_by_side():
    albums = [{"id": "1", "artist": "Light", "title": "The Whole"}, {"id": "2", "artist": "Hans Demo", "title": "Long Road Home"}]
    def named(text, **post): return mentioned_albums([Post("Feed", text, **post)], albums)
    assert named("Light up the night, we play the whole record") == {}
    assert named("LIGHT: The Whole (LP)") == {"1": ""}
    assert named("Hans Demo returns this winter with an album called long road home") == {"2": ""}
    assert named("Release day for Long Road Home!") == {}
    assert named("Release day for Long Road Home!", artist="Hans Demo", genre="Prog") == {"2": "Prog"}


def test_a_newsletter_line_with_the_surname_first_still_names_its_artist():
    mail = parse_mail(_mail("Just For Kicks <info@justforkicks.de>", "<p>DEMO, HANS</p><p>“Long Road Home ltd CD+Blu-ray”</p>"), "one")
    assert names_artist(mail.post, "Hans Demo")
    assert candidate_titles(mail.post.text) == ["Long Road Home"]


def test_a_shop_that_quotes_titles_gives_the_artist_and_not_the_label():
    def product(title): return {"title": title, "vendor": "Some Label", "product_type": "CD", "published_at": "2026-12-20T00:00:00Z",
                                "handle": "x", "tags": [], "images": [], "body_html": ""}
    links = release_refresh.shopify_links({"shop": "Shop", "base": "https://shop.example"}, {"products": [
        product('Northlight "Harbour (Re)Done" US Exclusive 2LP (PRE-ORDER)'),
        product('Hans Demo “Long Road Home” CD (NEW ARTIST & RELEASE)'), product('Hans Demo "Old One" Used CD'),
    ]}, TODAY)
    assert [(link["artist"], link["title"], link["format"], link["edition_name"], link["preorder"]) for link in links] == [
        ("Northlight", "Harbour (Re)Done", "2LP", "US Exclusive 2LP", True), ("Hans Demo", "Long Road Home", "CD", "CD", False)]


def test_a_pre_order_a_shop_listed_long_ago_stays_until_its_release():
    def product(title, body): return {"title": title, "vendor": "", "product_type": "CD", "published_at": "2026-06-15T00:00:00Z",
                                      "handle": "x", "tags": [], "images": [], "body_html": body}
    links = release_refresh.shopify_links({"shop": "Shop", "base": "https://shop.example"}, {"products": [
        product('Northlight "Harbour of Glass" CD (PRE-ORDER)', "Release date February 5, 2027"),
        product('Northlight "Old Rope" CD (PRE-ORDER)', "Release date July 5, 2026"),
        product('Northlight "Undated" CD (PRE-ORDER)', ""), product('Northlight "In Stock" CD', "Release date February 5, 2027"),
    ]}, TODAY)
    assert [(link["title"], link["release_date"]) for link in links] == [("Harbour of Glass", date(2027, 2, 5))]


@pytest.mark.parametrize(("headline", "body", "expected"), [
    ("Northlight announce new album ‘HARBOUR OF GLASS’", "<p>Northlight return with Harbour of Glass, released March 5th, 2027 via Example.</p>",
     ("Northlight", "Harbour of Glass", date(2027, 3, 5), "Album")),
    ("Mira Vale hasn’t thought about the old band", "<p>Mira Vale will release her new solo album, <em>Tidewater </em>, on January 15.</p>",
     ("Mira Vale", "Tidewater", date(2027, 1, 15), "Album")),
    ("Mira Vale remixes new Lanterns single", "<p>Mira Vale adds a verse. It comes as Lanterns' new album, <em>Elsewhere</em>, which is released on March 19.</p>",
     ("Lanterns", "Elsewhere", date(2027, 3, 19), "Album")),
    ("Northlight announce new EP \"Low Water\"", "<p>Northlight are back. Low Water will be released 5th March 2027</p>",
     ("Northlight", "Low Water", date(2027, 3, 5), "EP")),
    ("Northlight - ‘Low Water’ review: a calm return", "<p>Northlight sound rested.</p><p>Release date: November 6, 2026</p>",
     ("Northlight", "Low Water", date(2026, 11, 6), "Album")),
    ("Northlight announce new live album ‘Harbour Nights’", "<p>Northlight release Harbour Nights on March 5, 2027.</p>", None),
    ("Northlight announce 2027 tour", "<p>Northlight play Leeds on March 5, 2027.</p>", None),
    ("Northlight announce new album ‘Harbour of Glass’", "<p>Northlight give no day yet.</p>", None),
    ("Northlight announce new album ‘Harbour of Glass’", "<p>The band returns on release day, March 5, 2027.</p>", None),
])
def test_a_news_post_announces_an_album_only_with_its_artist_title_and_release_date(headline, body, expected):
    found = announced_album("Feed", "Prog", headline, body, date(2026, 12, 20))
    assert (found and (found.artist, found.title, found.release_date, found.release_type)) == expected


def _announced(genre="Prog"):
    return announced_album("Feed", genre, "Northlight announce new album ‘Harbour of Glass’",
                           "<p>Northlight release it on March 5, 2027.</p>", date(2026, 12, 20))


def test_an_album_no_database_lists_yet_is_added_from_the_news_after_asking_both():
    asked = []
    release = release_refresh.announced_release(
        _announced(), lambda entity, query: asked.append(entity), lambda artist, title: asked.append((artist, title)) or {}, TODAY)
    assert asked == ["release-group", ("Northlight", "Harbour of Glass")]
    assert (release["artist"], release["title"], release["release_date"], release["genre"], release["release_group_mbid"]) == (
        "Northlight", "Harbour of Glass", date(2027, 3, 5), "Prog", None)


@pytest.mark.parametrize(("changes", "kept"), [
    ({}, True), ({"first-release-date": "1999"}, False), ({"secondary-types": ["Live"]}, False),
])
def test_musicbrainz_facts_win_and_a_reissue_or_a_concert_is_left_out(changes, kept):
    group = {"id": "g1", "title": "Harbour of Glass", "primary-type": "Album", "first-release-date": "2027-03-12",
             "artist-credit": [{"name": "Northlight"}], "releases": [{"id": "r1"}], **changes}
    release = release_refresh.announced_release(_announced(), lambda *_a: {"release-groups": [group]}, None, TODAY)
    assert (release and (release["release_group_mbid"], release["release_date"])) == (("g1", date(2027, 3, 12)) if kept else None)


@pytest.mark.parametrize(("changes", "genre"), [
    ({}, "Metal"), ({"year": "1999"}, None), ({"format": ["CD", "Compilation"]}, None), ({"title": "Other Band - Harbour of Glass", "year": "1999"}, "Jazz"),
])
def test_discogs_gives_the_genre_and_tells_an_old_album(changes, genre):
    found = {"title": "Northlight (3) - Harbour Of Glass", "year": "2027", "format": ["CD", "Album"], "style": ["Doom Metal"], "genre": ["Rock"], **changes}
    release = release_refresh.announced_release(_announced("Jazz"), lambda *_a: None, lambda *_a: {"results": [found]}, TODAY)
    assert (release and release["genre"]) == genre


def test_a_woocommerce_shop_gives_dated_editions_and_leaves_out_merchandise_and_old_stock():
    def product(name, body="", formats=()): return {"name": name, "permalink": "https://shop.example/x", "images": [], "short_description": body,
                                                    "attributes": [{"name": "Format", "terms": [{"name": one} for one in formats]}] if formats else []}
    links = release_refresh.woocommerce_links({"shop": "Shop", "base": "https://shop.example"}, [
        product("Northlight &#8211; Nojin (CD)"), product("Northlight – Nojin (LP)"), product("PREORDER: Northlight – Nojin", "RELEASE DATE: 26/02/2027"),
        product("Mira Vale – Tidewater", "Release date is November 27, 2026.", ("2CD Digipak", "T-Shirt")),
        product("Mira Vale – Old Stock (CD)"), product("Mira Vale – Tidewater T-Shirt", "Release date is November 27, 2026."),
    ], TODAY)
    assert [(link["title"], link["format"], link["release_date"], link["preorder"]) for link in links] == [
        ("Nojin", "CD", date(2027, 2, 26), True), ("Nojin", "LP", date(2027, 2, 26), True), ("Tidewater", "2CD", date(2026, 11, 27), False)]


def test_every_site_is_listed_and_one_that_cannot_be_read_says_why():
    from datetime import datetime, timezone
    from music_app.services.release_sources import UNREADABLE, release_sources
    sites = release_sources({
        "feed:Louder": {"last_status": "ok", "last_finished_at": datetime(2026, 12, 26, tzinfo=timezone.utc), "item_count": 50},
        "shop:GEP": {"last_status": "refused", "last_finished_at": None, "item_count": 0},
    })
    by_name = {(site["kind"], site["name"]): site for site in sites}
    assert len(by_name) == len(sites) and by_name["news", "Louder"]["status"] == "ok"
    assert by_name["shop", "GEP"]["status"] == "unreadable" and by_name["shop", "GEP"]["reason"]
    assert by_name["news", "Kscope"]["status"] == "waiting"
    assert all(by_name["news", site["name"]]["reason"] for site in UNREADABLE)
    assert not {feed["name"] for feed in FEEDS} & {site["name"] for site in UNREADABLE}


def _group(title, artist, day, **changes):
    return {"id": f"group-{title}", "title": title, "primary-type": "Album", "first-release-date": day,
            "artist-credit": [{"name": artist}], "releases": [{"id": "release-1"}], "tags": [], **changes}


def test_a_newsletter_title_is_an_album_only_when_musicbrainz_dates_it_new_by_an_artist_the_mail_names():
    mail = parse_mail(_mail("Radiant Records <info@radiantrecords.com>", '<p>Northlight present "Harbour of Glass"</p>'), "one")
    def answer(*groups):
        return release_refresh.newsletter_release(mail, "Harbour of Glass", lambda _query: {"release-groups": list(groups)}, TODAY)
    found = answer(_group("Harbour of Glass", "Somebody Else", "2027-01-16"), _group("Harbour of Glass", "Northlight", "2027-01-16"))
    assert (found["artist"], found["release_date"], found["genre"], found["release_mbid"]) == ("Northlight", date(2027, 1, 16), "Prog", "release-1")
    assert answer(_group("Harbour of Glass", "Northlight", "2001-01-16")) is None
    assert answer(_group("Harbour of Glass", "Northlight", "2027-01-16", **{"secondary-types": ["Live"]})) is None
    assert answer(_group("Harbour of Glass II", "Northlight", "2027-01-16")) is None
    assert answer(_group("Harbour of Glass", "Northlight", "2027-01-16", tags=[{"name": "hip hop", "count": 3}])) is None


MAIL_CONFIG = {"ALBUM_HAVEN_RELEASE_MAIL_USER": "me", "ALBUM_HAVEN_RELEASE_MAIL_PASSWORD": "x"}


def test_the_mailbox_is_opened_read_only_and_only_new_newsletters_are_opened_newest_first():
    calls = []
    class Client:
        def __init__(self, host, timeout):
            calls.append(("connect", host))
        def login(self, user, password):
            calls.append(("login", user))
        def select(self, box, readonly):
            calls.append(("select", box, readonly))
        def uid(self, command, *arguments):
            calls.append((command, *arguments))
            if command == "search":
                return "OK", [b"1 2 3 4"]
            uid, what = arguments
            if "HEADER" in what:  # mail 3 is a person's letter: no list header
                return "OK", [part for n in (b"1", b"2", b"3", b"4") for part in ((
                    b"%b (UID %b BODY[HEADER.FIELDS (MESSAGE-ID)] {99}" % (n, n),
                    b"Message-ID: <mail-%b@example.test>\r\nFrom: a@b.example\r\n%b\r\n" % (
                        n, b"" if n == b"3" else b"List-Unsubscribe: <https://list.example/leave>\r\n")), b")")]
            return "OK", [(b"", _mail("Label <a@b.example>", "New album", mailing_list=True)), b")"]
        def logout(self):
            calls.append(("logout",))
    mails = read_new_mail(("imap.example", "me", "secret"), unread_of=lambda ids: set(ids) - {"<mail-1@example.test>"},
                          today=TODAY, connect=Client)
    assert [mail.message_id for mail in mails] == ["<mail-4@example.test>", "<mail-2@example.test>"]
    assert ("select", "INBOX", True) in calls and calls[-1] == ("logout",)
    assert [call[1] for call in calls if call[0] == "fetch" and "PEEK[]" in call[2]] == [b"4", b"2"]
    assert not [call for call in calls if call[0] == "fetch" and "PEEK" not in call[2]]
    assert newsletter_mailbox({**MAIL_CONFIG, "ALBUM_HAVEN_RELEASE_MAIL_PASSWORD": ""}) is None


def _product(artist, name, released, handle="album-cd"):
    return (f'<a href="https://www.justforkicks.de/shop/prog/{handle}" class="product-link">\n<div class="card product-box box-standard"><img src="https://www.justforkicks.de/a.jpeg?ts=1" class="product-image">'
            f'<div class="jfk-card-album-interpret">\n{artist}\n</div><div class="product-name">\n{name}\n</div>'
            f'<div class="jfk-coming-soon-release-date">V\u00d6-Datum: {released}</div></div></a>')


def test_just_for_kicks_pages_give_artist_edition_and_stated_date():
    links = release_refresh.just_for_kicks_links("".join((
        _product("URE, MIDGE", "Chapters   3CD Expanded Edition", "22.12.2026", "chapters-3cd"),
        _product("RPWL", "Some Album   LP sea smoke blue", "07.01.2027", "some-album-lp"),
        _product("NORTHLIGHT", "Logo   T-Shirt", "07.01.2027"),
        _product("NORTHLIGHT", "Undated   CD", "demn\u00e4chst"),
    )), TODAY)
    assert [(link["artist"], link["title"], link["format"], link["release_date"], link["preorder"]) for link in links] == [
        ("Midge Ure", "Chapters", "3CD", date(2026, 12, 22), False), ("RPWL", "Some Album", "LP", date(2027, 1, 7), True)]
    # Each album opens its own page, not the next one's.
    assert [link["url"].rsplit("/", 1)[1] for link in links] == ["chapters-3cd", "some-album-lp"]


def test_one_run_reads_each_source_once_and_looks_up_a_bounded_number_of_albums(monkeypatch):
    texts, lookups = [], []
    class Catalog(_SettledCatalog):
        def upsert_releases(self, releases): return len(list(releases))
        def upsert_shop_links(self, links): return len(list(links))
        def upsert_reviews(self, reviews, **_kwargs): return len(list(reviews))
        def member_sites_to_read(self): return []
        def newsletters_to_read(self, ids): return set(ids)
        def record_newsletter(self, *_args, **_kwargs): recorded.append(_args[0])
        def record_refresh(self, *_args, **_kwargs): pass
    recorded = []
    monkeypatch.setattr(release_refresh.musicbrainz_http, "get_json", lambda url, *_a, **_k: (lookups.append(url), ({}, {}))[1])
    text = " ".join(f'"Title number {n}"' for n in range(80))
    mails = [Mail(f"<{n}>", "Radiant Records", None, Post("Radiant Records", text, "Prog")) for n in range(3)]
    release_refresh.refresh_releases(
        MAIL_CONFIG, logger=logging.getLogger("test"),
        catalog=Catalog(), fetch=lambda _url, body=None: {}, fetch_text=lambda url: (texts.append(url), "<rss/>")[1],
        read_mail=lambda *_args, **_kwargs: mails, today=TODAY, pause=lambda _seconds: None)
    # The feeds, two shops' pages and the day's exchange rates.
    assert len([url for url in texts if "wikipedia" not in url and "apple" not in url]) == len(FEEDS) + 3
    assert len(texts) == len(set(texts))
    titles = [url for url in lookups if "/release-group?" in url]
    assert 0 < len(titles) <= release_refresh.NEWSLETTER_TITLES_PER_RUN and recorded == ["<0>"]
    assert lookups == titles, "albums are looked up by the covers job, not by the daily read"


def test_a_refused_newsletter_waits_for_the_next_run_and_three_refusals_end_the_step(monkeypatch):
    recorded, outcome = [], {}
    class Catalog(_SettledCatalog):
        def upsert_releases(self, releases): return len(list(releases))
        def upsert_shop_links(self, links): return len(list(links))
        def upsert_reviews(self, reviews, **_kwargs): return len(list(reviews))
        def member_sites_to_read(self): return []
        def newsletters_to_read(self, ids): return set(ids)
        def record_newsletter(self, message_id, **_kwargs): recorded.append(message_id)
        def releases_needing_details(self, limit): return []
        def record_refresh(self, source, *, status: str, **_kwargs): outcome[source] = status
    def run(refused):
        recorded.clear()
        monkeypatch.setattr(release_refresh.musicbrainz_http, "get_json", lambda url, *_a, **_k: (
            (None, {"status": "http_503"}) if any(f"mail+{n}" in url for n in refused) else ({}, {"status": "ok"})))
        mails = [Mail(f"<{n}>", "Shop", None, Post("Shop", f'"Mail {n}"', "Prog")) for n in range(5)]
        release_refresh.refresh_releases(
            MAIL_CONFIG, logger=logging.getLogger("test"),
            catalog=Catalog(), fetch=lambda _url, body=None: {}, fetch_text=lambda _url: "<rss/>",
            read_mail=lambda *_args, **_kwargs: mails, today=TODAY, pause=lambda _seconds: None)
    run({1})
    assert recorded == ["<0>", "<2>", "<3>", "<4>"] and outcome["newsletter-albums"] == "ok"
    run({0, 1, 2})
    assert recorded == [] and outcome["newsletter-albums"] == "refused"


def test_the_days_exchange_rates_are_read_from_the_central_banks_file():
    document = """<Cube><Cube time='2026-12-30'><Cube currency='USD' rate='1.0597'/><Cube currency='NOK' rate='10.6225'/></Cube></Cube>"""
    assert release_refresh.exchange_rates(document) == {"day": "2026-12-30", "rates": {"EUR": "1", "USD": "1.0597", "NOK": "10.6225"}}
    with pytest.raises(ValueError):
        release_refresh.exchange_rates("<html>moved</html>")


def test_one_failing_or_refusing_source_does_not_stop_the_others():
    class Catalog(_SettledCatalog):
        def __init__(self):
            self.recorded, self.links, self.reviews, self.sites, self.read = {}, [], [], [], {}
        def upsert_releases(self, releases):
            return len(list(releases))
        def upsert_shop_links(self, links):
            self.links += list(links)
            return len(self.links)
        def upsert_reviews(self, reviews, site_id=None):
            self.reviews += [(site_id, review.title) for review in reviews]
            return len(self.reviews)
        def member_sites_to_read(self):
            return [dict(site) for site in self.sites]
        def save_member_site_read(self, site_id, read):
            self.read[site_id] = (read["status"], read["reason"])
        def newsletters_to_read(self, message_ids):
            return set(message_ids)
        def record_refresh(self, source, *, status, error_class="", item_count=0):
            self.recorded[source] = status

    def fetch(url, body=None):
        if "listenbrainz" in url:
            raise OSError("network down")
        if "nuclearblast" in url:
            raise release_refresh.SourceRefused("nuclearblast")
        return {"products": []}

    catalog = Catalog()
    summary = release_refresh.refresh_releases(
        {}, logger=logging.getLogger("test"), catalog=catalog, fetch=fetch, fetch_text=lambda _url: "",
        today=TODAY, pause=lambda _seconds: None)
    assert summary["listenbrainz"] == "failed" and catalog.recorded["listenbrainz"] == "failed"
    assert catalog.recorded["shop:Nuclear Blast"] == "refused"
    assert catalog.recorded["shop:GEP"] == "ok"
    assert catalog.recorded["shop:Just For Kicks"] == "failed"  # a page without products is a changed page
    assert "newsletters" not in catalog.recorded  # no mailbox set


    # Sites members added are read with their own guarded fetch; one that fails is marked and the next is still read.
    review = ("<rss><channel><title>A Blog</title><item><title>Northlight – Low Water Review</title>"
              "<link>https://blog.example/low-water</link><description>Rating: 8/10</description></item></channel></rss>")
    site = lambda number, host: {  # noqa: E731
        "id": number, "address": f"https://{host}/", "name": host, "kind": "news", "reader": "feed", "read_url": f"https://{host}/feed"}
    catalog.sites = [site(1, "gone.example"), site(2, "blog.example")]
    asked = []

    def fetch_site(url):
        asked.append(url)
        if "gone" in url:
            raise OSError("no answer")
        return review

    release_refresh.refresh_releases(
        {}, logger=logging.getLogger("test"), catalog=catalog, fetch=fetch, fetch_text=lambda _url: "",
        fetch_site_text=fetch_site, today=TODAY, pause=lambda _seconds: None)
    assert asked == ["https://gone.example/feed", "https://blog.example/feed"]
    assert catalog.read == {1: ("unreadable", "The site could not be read last time."), 2: ("ok", "")}
    assert catalog.reviews == [(2, "Low Water")] and catalog.recorded["member-sites"] == "ok"


def test_musicbrainz_alone_lists_nobody_and_a_reissued_catalogue_does_not_fill_the_page():
    """Owner (2027-01-01): no flood of records nobody named."""
    releases = [_release("g0", "Nobody Here", "Silvery Dimensions", "2026-12-20"),
                _release("g1", "Listed Demo", "Named By Wikipedia", "2027-02-01"),
                *[_release(f"d{n}", "Drone Demo", f"Old Tape {n}", f"2026-12-{10 + n}") for n in range(9)]]
    tags = {f"artist-{name}": ["ambient", "rock"] for name in ("Nobody Here", "Listed Demo", "Drone Demo")}
    result = release_refresh.listenbrainz_releases(
        _fetch(releases, {}, tags), TODAY, (), {release_identity_key("Listed Demo", "Named by Wikipedia"): ""}, lambda _names: {"Drone Demo"})
    assert sorted(row["title"] for row in result) == ["Named By Wikipedia", "Old Tape 7", "Old Tape 8"]


_WIKI_TABLE = """intro
{| class="wikitable plainrowheaders"
|+ List of albums to be released in January 2027
|-
!
! scope="col" | Release date
! scope="col"| Artist
|-
!
! rowspan="2" scope="row" style="text-align: center;" | January<br>8
| [[Carissa's Wierd]]
| ''[[Somewhere Further Than Far Away]]''
|
| [[Nettwerk Music Group|Nettwerk]]
| <ref>{{cite web |title=One | Two}}</ref>
|-
|
| [[Diamante (musician)|Diamante]]
| ''Supernova''
|
|-
! scope="row"| January<br>9
| Band Demo<!-- hidden -->
| ''Live at Home''
|-
! scope="row"| TBA
| [[Someone]]
| ''[[Undated (album)|Undated]]'' || Pop
|}
"""


def test_wikipedias_list_gives_each_album_its_day_and_leaves_out_concerts():
    pages = {"https://en.wikipedia.org/wiki/List_of_2026_albums?action=raw": "* [[List of 2026 albums (July–December)]]\n* [[List of 2026 albums (January–June)]]"}
    asked = []
    def fetch(url):
        asked.append(url)
        return pages.get(url, _WIKI_TABLE if "2026_albums_(July" in url else "")
    albums = release_calendars.read_wikipedia(fetch, TODAY)
    assert [(album.release_date.month, album.release_date.day, album.artist, album.title) for album in albums] == []
    assert len(asked) == 2 and "January" not in asked[1], "a half year long past is not read"
    rows = list(release_calendars.wikipedia_albums(_WIKI_TABLE, 2027))
    assert rows[:2] == [(date(2027, 1, 8), "Carissa's Wierd", "Somewhere Further Than Far Away"), (date(2027, 1, 8), "Diamante", "Supernova")]
    listed = release_calendars.read_wikipedia(lambda _url: _WIKI_TABLE, date(2027, 1, 5))
    assert {album.title for album in listed} >= {"Supernova"} and "Live at Home" not in {album.title for album in listed}


def test_the_most_played_chart_lends_its_genre_and_skips_what_is_left_out():
    def album(artist, name, day, genre): return {"artistName": artist, "name": name, "releaseDate": day, "genres": [{"name": genre}, {"name": "Music"}]}
    chart = json.dumps({"feed": {"results": [
        album("Singer Demo", "New Songs", "2026-12-18", "Pop"), album("Rapper Demo", "Bars", "2026-12-18", "Hip-Hop/Rap"),
        album("Old Demo", "Hits", "1999-01-01", "Pop"), album("Various Artists", "Party", "2026-12-18", "Pop")]}})
    assert [(found.artist, found.title, found.genre) for found in release_calendars.read_most_played(lambda _url: chart, TODAY)] == [
        ("Singer Demo", "New Songs", "Pop")]


def test_last_fm_names_the_artists_close_enough():
    asked = []
    def fetch(url):
        asked.append(url)
        return {"similarartists": {"artist": [{"name": "Close", "match": "0.8"}, {"name": "Far", "match": "0.05"}]}}
    assert release_near_artists.similar_artists("https://last.example/", "k", "Steven Wilson", fetch) == [("Close", 0.8)]
    assert "artist=Steven+Wilson" in asked[0]
