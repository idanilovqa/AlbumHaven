"""Reviews among feed posts, and a site a member adds by address: what is read, and what is refused."""
from datetime import date

import pytest

from music_app.services import release_member_sites
from music_app.services.release_feeds import read_posts
from music_app.services.release_member_sites import SiteUnreadable, discover, read_site, check_member_site, site_address
from music_app.services.release_reviews import is_reissue, post_review, review_subject, review_verdict
from music_app.services.release_sources import BUILT_IN_HOSTS, built_in_source_keys, release_sources

TODAY = date(2026, 12, 28)


def _rss(*items: str, title: str = "A Blog") -> str:
    return f"<rss><channel><title>{title}</title>{''.join(items)}</channel></rss>"


def _item(title: str, body: str = "", link: str = "https://blog.example/post", extra: str = "") -> str:
    return (f"<item><title>{title}</title><link>{link}</link><pubDate>Sun, 27 Dec 2026 10:00:00 GMT</pubDate>"
            f"<description><![CDATA[{body}]]></description>{extra}</item>")


def test_a_headline_names_the_reviewed_album_and_news_names_none():
    assert review_subject("Northlight – ‘Low Water’ review: a calm return") == ("Northlight", "Low Water", True)
    assert review_subject("Northlight – Low Water Review") == ("Northlight", "Low Water", True)
    assert review_subject("Album Review: Northlight - Low Water") == ("Northlight", "Low Water", True)
    assert review_subject('Northlight  "Low Water" (2026)') == ("Northlight", "Low Water", True)
    assert review_subject("Northlight – Low Water") == ("Northlight", "Low Water", False)
    assert review_subject("Northlight – announce 2027 tour") is None
    # The Guardian's form: the artist, a colon, the album, then what the critic made of it.
    assert review_subject("Northlight: Low Water review – a calm and patient return") == ("Northlight", "Low Water", True)
    assert review_subject("Northlight: Low Water album review – a calm return") == ("Northlight", "Low Water", True)
    assert review_subject("Low Water review – a calm and patient return") is None
    assert review_subject("The best albums of the year: Low Water review – a calm return") is None
    assert review_subject("Our column: Northlight – Low Water review – a calm return") != ("Our column", "Northlight – Low Water", True)
    assert review_subject("Ten things we learned this week") is None
    # A column's name is not the artist; a sentence or a list names no artist at all.
    assert review_subject("Grumpy Column Reviews With Dave: Northlight – Low Water") == ("Northlight", "Low Water", True)
    assert review_subject("Northlight Makes a Group Effort Out of Soul-Searching on ‘Low Water’") is None
    assert review_subject("Best Of 2026 – Dave: Low Water") is None
    assert review_subject("Rave reviews for Northlight singles – “Low” and “Water”") is None
    assert review_subject("Northlight Sound Revitalized on ‘Low Water’") is None
    assert review_subject("Northlight – ‘Low Water’ EP review: another step closer") == ("Northlight", "Low Water", True)
    assert review_subject("Northlight – Low Water (US Dates 1975–1980) – Review") == ("Northlight", "Low Water (US Dates 1975–1980)", True)
    # A concert review is no album review; a live album's is.
    assert review_subject("Live Review: Northlight – 12 Dec 2026, at The Old Hall, Norwich") is None
    assert review_subject("Album Review: Northlight – Live at The Old Hall") == ("Northlight", "Live at The Old Hall", True)


def test_an_album_reviewed_with_a_book_keeps_its_own_name_and_a_box_of_old_albums_is_no_review():
    """Owner (2027-01-01): Rick Wakeman's album had no cover, and a 5 LP box set stood among the reviews."""
    assert review_subject("Keys Demo – Return To Mars & The Wizard! (Album and Book Review)") == ("Keys Demo", "Return To Mars", True)
    assert review_subject("Keys Demo – Salt & Water (Album Review)") == ("Keys Demo", "Salt & Water", True)
    feed = {"name": "Site", "genre": "", "url": "https://site.example/feed"}
    entry = {"title": "Northlight – 1968-1972 High Fidelity 5 LP Box Set (Review)", "link": "https://site.example/box"}
    assert post_review(feed, entry, "A superb box.", date(2026, 12, 1), every_post=True) is None
    kept = post_review(feed, {**entry, "title": "Northlight – Low Water (Review)"}, "Fine.", date(2026, 12, 1), every_post=True)
    assert (kept.artist, kept.title) == ("Northlight", "Low Water")


def test_the_verdict_is_the_reviewers_own_and_absent_when_none_is_given():
    assert review_verdict("Good songs.\nRating: 3.5/5.0\nDR: 6 | Format Reviewed: 320 kbps") == "3.5 / 5"
    assert review_verdict("Good songs.\nRating : Great") == "Great"
    assert review_verdict("Good songs.\n★★★★☆") == "★★★★☆"
    assert review_verdict("A fine record. 8 out of 10") == "8 / 10"
    assert review_verdict("Track 3/4 time opens it. " + "x" * 600) == ""
    assert review_verdict("Хороший альбом. Очень рекомендую!") == "Очень рекомендую"
    assert review_verdict("It has songs.") == ""


def test_a_feeds_reviews_carry_verdict_link_and_picture_and_other_posts_are_left_out():
    document = _rss(
        _item("Northlight – Low Water Review", "<p>Good.</p><p>Rating: 4.0/5.0</p><img src='https://blog.example/a.jpg'>",
              "https://blog.example/low-water"),
        _item("Northlight announce 2027 tour", "<p>Dates.</p>", "https://blog.example/tour"),
        _item("Mira Vale – Lanterns", "<p>No rating here.</p>", "https://blog.example/lanterns"),
        _item("Mira Vale – Elsewhere Review", "<p>Fine.</p>", "javascript:alert(1)"),
    )
    reviews = read_posts({"name": "A Blog", "genre": "", "url": "https://blog.example/feed"}, document, TODAY)[2]
    assert [(r.source, r.artist, r.title, r.verdict, r.url, r.image_url, r.posted) for r in reviews] == [
        ("feed:A Blog", "Northlight", "Low Water", "4.0 / 5", "https://blog.example/low-water",
         "https://blog.example/a.jpg", date(2026, 12, 27)),
    ]
    # A site whose headlines mostly name an artist and an album is a review site: the unrated post counts too.
    most = read_posts({"name": "A Blog", "genre": "", "url": "u", "reviews": "most", "source": "site:7"}, document, TODAY)[2]
    assert [(r.source, r.title) for r in most] == [("site:7", "Low Water"), ("site:7", "Lanterns")]


def test_an_atom_post_gives_its_own_link_not_its_comment_or_edit_links():
    atom = ('<feed xmlns="http://www.w3.org/2005/Atom"><title>Voyager</title><entry><title>Northlight "Low Water" (2026)</title>'
            '<link rel="replies" href="https://blog.example/comments"/><link rel="alternate" href="https://blog.example/low-water"/>'
            '<link rel="self" href="https://blog.example/api/1"/><published>2026-12-27T10:00:00Z</published>'
            '<content type="html">&lt;p&gt;Настоятельно рекомендую.&lt;/p&gt;</content></entry></feed>')
    reviews = read_posts({"name": "Voyager", "genre": "Prog", "url": "u", "reviews": "all"}, atom, TODAY)[2]
    assert [(r.url, r.verdict) for r in reviews] == [("https://blog.example/low-water", "Настоятельно рекомендую")]


@pytest.mark.parametrize(("raw", "stored"), [
    ("blog.example", "https://blog.example/"),
    (" https://WWW.Blog.Example/reviews?page=1#top ", "https://www.blog.example/reviews?page=1"),
    ("http://blog.example:8080/feed", "http://blog.example:8080/feed"),
])
def test_an_address_is_stored_in_one_form(raw, stored):
    assert site_address(raw) == stored


@pytest.mark.parametrize("raw", [
    "", "localhost", "ftp://blog.example/", "file:///etc/hosts", "https://user:secret@blog.example/",
    "https://blog.example/a b", "javascript:alert(1)", "x" * 2100,
])
def test_an_address_that_is_not_a_plain_web_address_is_refused(raw):
    with pytest.raises(ValueError):
        site_address(raw)


def _site(pages: dict[str, str]):
    asked = []

    def fetch(url: str) -> str:
        asked.append(url)
        if url not in pages:
            raise OSError("no such page")
        return pages[url]

    return fetch, asked


def test_a_site_is_found_by_its_feed_link_its_usual_feed_address_or_its_shop_catalogue():
    feed = _rss(_item("Northlight – Low Water Review"))
    page = '<html><head><link rel="alternate" type="application/rss+xml" href="/posts.xml"></head></html>'
    fetch, _ = _site({"https://blog.example/": page, "https://blog.example/posts.xml": feed})
    assert discover("https://blog.example/", fetch) == {
        "name": "A Blog", "kind": "news", "reader": "feed", "read_url": "https://blog.example/posts.xml"}
    fetch, _ = _site({"https://blog.example/": feed})
    assert discover("https://blog.example/", fetch)["read_url"] == "https://blog.example/"
    fetch, _ = _site({"https://blog.example/": "<html></html>", "https://blog.example/feeds/posts/default": feed})
    assert discover("https://blog.example/", fetch)["read_url"] == "https://blog.example/feeds/posts/default"
    fetch, _ = _site({"https://shop.example/": "<html></html>",
                      "https://shop.example/products.json?limit=250": '{"products": [{"title": "x"}]}'})
    assert discover("https://shop.example/", fetch) == {
        "name": "shop.example", "kind": "shop", "reader": "shopify", "read_url": "https://shop.example/products.json?limit=250"}


def test_a_site_with_nothing_to_read_says_why():
    fetch, asked = _site({"https://blog.example/": "<html><body>Hello</body></html>"})
    with pytest.raises(SiteUnreadable) as nothing:
        discover("https://blog.example/", fetch)
    assert nothing.value.reason == release_member_sites.NOTHING_FOUND
    assert len(asked) == 7  # the page, four usual feed addresses, two shop catalogues: never more
    with pytest.raises(SiteUnreadable) as silent:
        discover("https://gone.example/", _site({})[0])
    assert silent.value.reason == release_member_sites.NO_ANSWER

    def blocked(_url):
        raise SiteUnreadable(release_member_sites.BLOCKED)

    with pytest.raises(SiteUnreadable) as refused:
        discover("https://blog.example/", blocked)
    assert refused.value.reason == release_member_sites.BLOCKED
    # A site that stops answering halfway is given up within the time allowed, not asked seven times.
    ticks = iter(range(0, 1000, 20))
    with pytest.raises(SiteUnreadable):
        discover("https://blog.example/", _site({"https://blog.example/": "<html></html>"})[0], clock=lambda: next(ticks))


class _Catalog:
    def __init__(self):
        self.reviews, self.links, self.saved = [], [], {}

    def upsert_reviews(self, reviews, *, site_id=None):
        self.reviews += [(site_id, review.title) for review in reviews]

    def upsert_shop_links(self, links):
        self.links += list(links)

    def save_member_site_read(self, site_id, read):
        self.saved[site_id] = dict(read)


def test_a_members_site_is_read_and_its_state_recorded_readable_or_not():
    feed = _rss(_item("Northlight – Low Water Review", "<p>Rating: 8/10</p>"))
    catalog = _Catalog()
    site = {"id": 7, "address": "https://blog.example/", "name": "blog.example", "kind": "news", "reader": "", "read_url": ""}
    after = check_member_site(catalog, site, _site({"https://blog.example/": feed})[0], TODAY)
    assert (after["status"], after["name"], after["reader"]) == ("ok", "A Blog", "feed")
    assert catalog.reviews == [(7, "Low Water")] and catalog.saved[7]["status"] == "ok"
    # Its address is known now: the next read asks the feed only.
    fetch, asked = _site({"https://blog.example/": feed})
    check_member_site(catalog, after, fetch, TODAY)
    assert asked == ["https://blog.example/"]
    gone = check_member_site(catalog, {**site, "id": 8}, _site({})[0], TODAY)
    assert (gone["status"], gone["reason"], gone["name"]) == ("unreadable", release_member_sites.NO_ANSWER, "blog.example")
    broken = check_member_site(catalog, after, _site({})[0], TODAY)
    assert (broken["status"], broken["reason"]) == ("unreadable", release_member_sites.FAILED)


def test_a_members_shop_gives_editions_marked_as_that_sites():
    catalogue = ('{"products": [{"title": "Northlight \\"Low Water\\" CD", "published_at": "2026-12-20T00:00:00Z", "vendor": "Northlight",'
                 ' "product_type": "CD", "handle": "low-water", "tags": [], "images": [], "body_html": ""}]}')
    site = {"id": 9, "name": "shop.example", "reader": "shopify", "read_url": "https://shop.example/products.json?limit=250"}
    reviews, links = read_site(site, lambda _url: catalogue, TODAY)
    assert reviews == [] and [(link["shop"], link["site_id"], link["title"]) for link in links] == [("shop.example", 9, "Low Water")]


def test_the_list_shows_each_members_own_sites_and_switches():
    own = {"id": 7, "address": "https://blog.example/", "name": "A Blog", "kind": "news", "status": "unreadable",
           "reason": release_member_sites.NOTHING_FOUND, "checked_at": None}
    sources = {source["name"]: source for source in release_sources(
        {}, switched_off={"feed:Blabbermouth", "site:7"}, member_sites=[own])}
    assert (sources["Blabbermouth"]["key"], sources["Blabbermouth"]["enabled"]) == ("feed:Blabbermouth", False)
    assert sources["Angry Metal Guy"]["enabled"] is True and sources["Angry Metal Guy"]["own"] is False
    assert sources["Prog Archives"]["key"] == "" and sources["Prog Archives"]["enabled"] is False
    assert {key: sources["A Blog"][key] for key in ("key", "id", "own", "enabled", "status", "reason")} == {
        "key": "site:7", "id": 7, "own": True, "enabled": False, "status": "unreadable",
        "reason": release_member_sites.NOTHING_FOUND}
    assert "feed:Blabbermouth" in built_in_source_keys() and "site:7" not in built_in_source_keys()
    assert {"angrymetalguy.com", "progarchives.com", "justforkicks.de"} <= BUILT_IN_HOSTS


@pytest.mark.parametrize("title", [
    "Rhino High Fidelity: Machine Head (1972)", "Pink Floyd – Wish You Were Here (50th Anniversary)",
    "Yes: Fragile (Super Deluxe Edition)", "King Crimson - Red (Expanded Edition)", "Rush: Moving Pictures Box Set",
    "Genesis - Selling England by the Pound (2026 Remaster)", "Camel: The Ultimate Collection", "Gong - You (reissue)",
])
def test_a_new_edition_of_an_old_album_is_not_a_review_of_a_new_one(title):
    assert is_reissue(title) is True


@pytest.mark.parametrize("title", ["Remastering the Self", "Opeth - Deliverance", "The Anniversary Party", "Boxer"])
def test_an_ordinary_title_is_not_taken_for_a_new_edition(title):
    assert is_reissue(title) is False


def test_angry_metal_guys_scale_word_is_printed_as_its_number():
    feed = {"name": "Angry Metal Guy", "url": "https://amg.example/feed"}
    entry = {"title": "Steelbound – Mixed Feelings Review", "link": "https://amg.example/steelbound"}
    review = post_review(feed, entry, "<p>Fine riffs.</p><p>Rating: Very Good!</p>", TODAY, every_post=True)
    assert (review.verdict, review.score) == ("3.5 / 5", 70)
