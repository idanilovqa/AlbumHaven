"""An artist's biography: which text, in which language, from whom (Delivery 7). Every name is invented."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from music_app.services.artist_biography import ArtistBiographyProcessor, plain_profile
from music_app.services.musicbrainz_series_wikipedia import NOT_FOUND, summary_url, wikidata_url

NOW = datetime(2026, 12, 22, 8, 0, tzinfo=timezone.utc)


def summary(language, title="Velnar", text="Velnar is a folk band."):
    return {"type": "standard", "title": title, "extract": text,
            "content_urls": {"desktop": {"page": f"https://{language}.wikipedia.org/wiki/{title}"}}}


def url(language, title="Velnar"):
    return summary_url({"language": language, "title": title})


def sitelinks(*languages):
    return {"entities": {"Q42": {"sitelinks": {
        f"{language}wiki": {"url": f"https://{language}.wikipedia.org/wiki/Velnar"} for language in languages}}}}


class Discogs:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def artist(self, artist_id):
        self.asked.append(artist_id)
        return self.answer


PROFILE = {"classification": "complete", "artist": {"name": "Velnar", "profile": "Folk band from [url=http://x.test]Sweden[/url]."}}


def look_up(answers, *, discogs=PROFILE, rests=False, **subject):
    stored, asked = [], []

    class Repository:
        def claim_due(self, *, now, discogs):
            self.discogs = discogs
            return {"subject_kind": "musicbrainz", "subject_id": "x", "wikipedia_urls": [], "wikidata_item": None,
                    "country_code": None, "discogs_artist_id": 77, **subject}

        def store(self, *, found, **values):
            stored.append(found)
            self.stored = values

    def get_json(address):
        asked.append(address)
        return answers.get(address, NOT_FOUND)

    client = Discogs(discogs) if discogs else None
    repository = Repository()
    result = ArtistBiographyProcessor(repository=repository, discogs=client, get_json=get_json, now=lambda: NOW,
                                      rests=lambda: rests).process_next(worker_id="lane")
    look_up.stored = repository.stored
    return stored[0], asked, client, result


def test_the_english_article_of_the_musicbrainz_link_comes_first_with_its_licence():
    found, asked, discogs, result = look_up(
        {url("en"): summary("en")}, wikidata_item="Q42", country_code="SE",
        wikipedia_urls=["https://sv.wikipedia.org/wiki/Velnar", "https://en.wikipedia.org/wiki/Velnar"])
    assert found == {"source": "wikipedia", "body": "Velnar is a folk band.", "title": "Velnar", "language": "en",
                     "url": "https://en.wikipedia.org/wiki/Velnar", "license": "CC BY-SA 4.0",
                     "license_url": "https://creativecommons.org/licenses/by-sa/4.0/"}
    assert asked == [url("en")] and discogs.asked == [] and result["processed"]


def test_wikidata_finds_the_english_article_before_the_artists_own_language():
    found, asked, _discogs, _result = look_up(
        {wikidata_url("Q42"): sitelinks("sv", "en"), url("en"): summary("en")}, wikidata_item="Q42", country_code="SE",
        wikipedia_urls=["https://sv.wikipedia.org/wiki/Velnar"])
    assert found["language"] == "en" and asked == [wikidata_url("Q42"), url("en")]


def test_without_an_english_article_the_artists_own_language_is_used_never_a_strangers():
    answers = {wikidata_url("Q42"): sitelinks("de", "sv"), url("sv"): summary("sv", text="Velnar är ett folkband."),
               url("de"): summary("de")}
    assert look_up(answers, wikidata_item="Q42", country_code="SE")[0]["language"] == "sv"
    # Neither English nor the country's language: Discogs, not an article nobody asked for.
    assert look_up(answers, wikidata_item="Q42", country_code="PL")[0]["source"] == "discogs"
    # MusicBrainz's one link stands for the artist's own language when the country says nothing.
    assert look_up({url("et"): summary("et")}, wikipedia_urls=["https://et.wikipedia.org/wiki/Velnar"])[0]["language"] == "et"


def test_a_page_listing_namesakes_falls_through_to_discogs():
    found, _asked, _discogs, _result = look_up(
        {url("en"): {**summary("en"), "type": "disambiguation"}}, wikipedia_urls=["https://en.wikipedia.org/wiki/Velnar"])
    assert found == {"source": "discogs", "body": "Folk band from Sweden.", "title": "Velnar", "language": None,
                     "url": "https://www.discogs.com/artist/77", "license": "CC0 1.0",
                     "license_url": "https://creativecommons.org/publicdomain/zero/1.0/"}


@pytest.mark.parametrize("case", [
    {"answers": {url("en"): None}, "wikipedia_urls": ["https://en.wikipedia.org/wiki/Velnar"]},
    {"answers": {wikidata_url("Q42"): None}, "wikidata_item": "Q42"},
    {"answers": {}, "discogs": {"classification": "provider_unavailable"}},
    {"answers": {}, "rests": True},
])
def test_an_outage_or_a_resting_discogs_is_no_answer(case):
    answers = case.pop("answers")
    found, _asked, _discogs, result = look_up(answers, **case)
    assert found is None and not result["processed"] and result["state"] == "retry_wait"


def test_a_resting_discogs_is_no_failure_of_the_artist():
    _found, _asked, discogs, _result = look_up({}, rests=True)
    assert discogs.asked == [] and look_up.stored["waits"] and look_up.stored["due_at"] - NOW == timedelta(hours=1)
    look_up({}, discogs={"classification": "provider_unavailable"})
    assert not look_up.stored["waits"], "an outage is a failure of the artist: the store rests it"


def test_after_an_outage_nobody_is_asked_for_a_while():
    """The worker's other steps go on during an outage: each pass must not fail one more artist."""
    claimed, clock = [], [NOW]

    class Repository:
        def claim_due(self, **_values):
            claimed.append(clock[0])
            return {"subject_kind": "musicbrainz", "subject_id": "x", "wikidata_item": None, "country_code": None,
                    "wikipedia_urls": ["https://en.wikipedia.org/wiki/Velnar"], "discogs_artist_id": None}

        def store(self, **_values):
            pass

    step = ArtistBiographyProcessor(repository=Repository(), get_json=lambda _address: None, now=lambda: clock[0])
    assert step.process_next(worker_id="lane")["state"] == "retry_wait"
    assert step.process_next(worker_id="lane") == {"processed": False, "state": "idle"} and len(claimed) == 1
    clock[0] = NOW + timedelta(minutes=15)
    step.process_next(worker_id="lane")
    assert len(claimed) == 2


def test_nobody_has_a_text():
    assert look_up({}, discogs={"classification": "not_found"})[0] is False
    assert look_up({}, discogs_artist_id=None)[0] is False
    nameless = {"classification": "complete", "artist": {"name": " ", "profile": "Folk band."}}
    assert look_up({}, discogs=nameless)[0] is False, "a text never stands without the name of its page"


def test_without_a_discogs_key_a_text_stored_from_discogs_stays():
    found, _asked, _discogs, result = look_up({}, discogs=None)
    assert found is None and look_up.stored["waits"] and look_up.stored["due_at"] - NOW == timedelta(days=90)
    assert result["processed"], "no outage: the next artist is looked up"
    # An artist Discogs does not know has no text to keep.
    assert look_up({}, discogs=None, discogs_artist_id=None)[0] is False


def test_artists_that_left_the_library_do_not_end_the_step():
    class Repository:
        def claim_due(self, **_values):
            return {}

    step = ArtistBiographyProcessor(repository=Repository(), get_json=lambda _address: None, now=lambda: NOW)
    assert step.process_next(worker_id="lane")["processed"]


def test_a_discogs_profile_loses_its_markup_and_the_sentences_that_name_nobody():
    assert plain_profile("[b]Velnar[/b] was formed by [a=Ada Birk (2)] in [i]1980[/i].\r\n\r\nSigned to [l=Quiet].") \
        == "Velnar was formed by Ada Birk in 1980. Signed to Quiet."
    assert plain_profile("Folk band. Split from [a123456] in 1990. Reformed 1999.") == "Folk band. Reformed 1999."
    assert plain_profile("[a1]") == "" and plain_profile(None) == ""
    # A release or master is linked by its number, also as "[r=123]": no bare number is shown.
    assert plain_profile("Folk band. Debut was [r=123456]. See [m=77] too. Plays [g=Folk].") == "Folk band. Plays Folk."
    assert plain_profile("Folk band.[img=https://x.test/a.jpg] From\x00 Sweden.") == "Folk band. From Sweden."
