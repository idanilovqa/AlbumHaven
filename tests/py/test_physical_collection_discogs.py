import pytest

from music_app.services.physical_collection_discogs import DiscogsEditions, DiscogsUnavailable, album_match_key


def editions(answers, *, configured=True, clock=lambda: 0.0):
    calls = []

    def get_json(path, params):
        calls.append((path, {key: value for key, value in params.items() if value not in ("", None)}))
        return answers(path, params)

    return DiscogsEditions(get_json, configured=configured, clock=clock), calls


def result(release_id=11, title="Sample Band - First Record"):
    return {"id": release_id, "title": title, "year": "1973", "country": "UK", "format": ["Vinyl", "LP"],
            "label": ["Sample Label"], "catno": "SL 804", "thumb": "https://img.example.test/a.jpg", "master_id": 5}


def test_album_match_key_ignores_case_accents_punctuation_article_and_bracketed_suffixes():
    assert album_match_key("The Sample Band", "Fírst Record (Remastered) [2011]") == album_match_key("sample band", "First record")
    assert album_match_key("Sample Band", "First Record") != album_match_key("Sample Band", "Second Record")
    assert album_match_key("Sample Band", "First Record = Premier Disque") == album_match_key("Sample Band", "First Record")
    assert album_match_key("Sample Band", "( )").endswith("\x1f")


def test_search_tries_barcode_both_ways_then_catalogue_number_then_text_and_stops_at_the_first_hit():
    lookup, calls = editions(lambda _path, params: {"results": [result()] if params.get("catno") else []})
    rows = lookup.search("0 724382 975229", format="Vinyl", country="UK", year="1973")
    assert [step[1].get("barcode") or step[1].get("catno") or step[1].get("q") for step in calls] == [
        "0724382975229", "724382975229", "0 724382 975229"]
    assert all(step[1]["type"] == "release" and step[1]["format"] == "Vinyl" for step in calls)
    assert rows == [{"release_id": 11, "master_id": 5, "artist": "Sample Band", "title": "First Record", "year": 1973, "country": "UK",
                     "format": "Vinyl, LP", "label": "Sample Label", "catalog_number": "SL 804", "thumbnail_url": "https://img.example.test/a.jpg"}]


def test_text_that_is_not_a_barcode_skips_the_barcode_steps_and_an_empty_search_asks_nothing():
    lookup, calls = editions(lambda _path, _params: {"results": []})
    assert lookup.search("SL 804") == []
    assert [sorted(set(step[1]) & {"barcode", "catno", "q"}) for step in calls] == [["catno"], ["q"]]
    assert lookup.search("   ") == [] and len(calls) == 2


def test_album_editions_reads_the_master_versions_and_falls_back_to_a_release_search():
    def answers(path, params):
        if path == "/database/search" and params["type"] == "master":
            return {"results": [{"id": 5}]}
        return {"filter_facets": [{"id": "format", "values": [{"value": "Vinyl"}, {"value": "CD"}]}, {"id": "released", "values": [{"value": "1973"}]},
                                  {"id": "label", "values": [{"value": "Sample Label"}]}],
                "versions": [{"id": 21, "title": "First Record", "released": "1973-03-01", "country": "UK", "major_formats": ["Vinyl"],
                              "format": "LP, Album", "label": "Sample Label", "catno": "SL 804", "thumb": "http://insecure.example.test/a.jpg"}]}
    lookup, calls = editions(answers)
    found = lookup.album_editions("Sample Band", "First Record", country="UK")
    rows = found["editions"]
    assert found["choices"] == {"format": ["Vinyl", "CD"], "year": ["1973"]}
    assert calls[1] == ("/masters/5/versions", {"per_page": 100, "sort": "released", "country": "UK"})
    assert rows == [{"release_id": 21, "master_id": 5, "artist": "Sample Band", "title": "First Record", "year": 1973, "country": "UK",
                     "format": "Vinyl, LP, Album", "label": "Sample Label", "catalog_number": "SL 804", "thumbnail_url": ""}]

    lookup, calls = editions(lambda _path, params: {"results": [] if params["type"] == "master" else [result()]})
    found = lookup.album_editions("Sample Band", "First Record")
    assert [row["release_id"] for row in found["editions"]] == [11] and found["choices"] == {}


def test_release_facts_are_normalised_for_storage():
    lookup, _calls = editions(lambda _path, _params: {
        "id": 21, "master_id": 5, "title": " First  Record ", "year": 1973, "country": "UK", "thumb": "https://img.example.test/a.jpg",
        "artists": [{"name": "Sample Band (2)"}, {"name": "Guest"}], "labels": [{"name": "Sample Label", "catno": "SL 804"}],
        "formats": [{"name": "Vinyl", "descriptions": ["LP", "Album"]}], "identifiers": [{"type": "Barcode", "value": "0 724382-975229"}], "images": [{"uri": "https://img.example.test/big.jpg"}]})
    assert lookup.release(21) == {
        "release_id": 21, "master_id": 5, "artist": "Sample Band, Guest", "title": "First Record",
        "album_match_key": album_match_key("Sample Band, Guest", "First Record"), "year": 1973, "country": "UK", "format": "Vinyl, LP, Album",
        "label": "Sample Label", "catalog_number": "SL 804", "barcode": "0724382975229", "thumbnail_url": "https://img.example.test/a.jpg", "cover_url": "https://img.example.test/big.jpg"}


@pytest.mark.parametrize("configured, answer, reason", [(False, {}, "not_configured"), (True, None, "unreachable")])
def test_no_key_or_no_answer_is_reported_and_never_an_empty_result(configured, answer, reason):
    lookup, calls = editions(lambda _path, _params: answer, configured=configured)
    with pytest.raises(DiscogsUnavailable, match=reason):
        lookup.search("SL 804")
    assert len(calls) == (0 if not configured else 1)


def test_the_process_stays_under_the_per_minute_allowance_and_recovers_after_a_minute():
    now = [0.0]
    lookup, calls = editions(lambda _path, _params: {"id": 21}, clock=lambda: now[0])
    for _ in range(50):
        lookup.release(21)
    with pytest.raises(DiscogsUnavailable, match="busy"):
        lookup.release(21)
    assert len(calls) == 50
    now[0] = 61.0
    assert lookup.release(21)["release_id"] == 21
