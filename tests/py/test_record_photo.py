from datetime import datetime, timezone
from decimal import Decimal
import io
import json
from types import SimpleNamespace

import pytest
from PIL import Image

from music_app.services.physical_collection_discogs import DiscogsEditions
from music_app.services.record_photo import PhotoReadingUnavailable, PhotoUnreadable, RecordPhotoReader, prepare_photo

anthropic = pytest.importorskip("anthropic")
FACTS = {"artist": "Sample Band", "title": "First Record", "label": "Sample Label", "catalog_number": "SL 001", "barcode": ""}


def picture(size=(3000, 1500)):
    image, output = Image.new("RGB", size, "white"), io.BytesIO()
    exif = Image.Exif()
    exif[0x0112] = 6  # Turned: the camera was held upright.
    exif[0x010F] = "Camera Maker"
    exif.get_ifd(0x8825)[1] = "N"
    image.save(output, "JPEG", exif=exif)
    return output.getvalue()


class Spending:
    """ops.record_photo_spending as the reader's three statements see it."""

    def __init__(self):
        self.rows = {}

    def __call__(self, _url):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, statement, values):
        found = []
        if statement.startswith("select"):
            month, most, cap = values
            found = [{"key_slot": slot} for slot, row in self.rows.items() if row["spent"] + row["held"] + most > cap]
        elif statement.startswith("insert"):
            row = self.rows.setdefault(values["slot"], {"held": Decimal(0), "spent": Decimal(0), "calls": 0})
            if row["spent"] + row["held"] + values["most"] <= values["cap"]:
                row["held"] += values["most"]
                row["calls"] += 1
                found = [values["slot"]]
        else:
            held, spent, slot, _month = values
            self.rows[slot]["held"] -= held
            self.rows[slot]["spent"] += spent
        return SimpleNamespace(fetchall=lambda: found, fetchone=lambda: found[0] if found else None)


class Client:
    def __init__(self, *answers):
        self.answers, self.requests, self.secrets = list(answers), [], []

    def __call__(self, secret):
        self.secrets.append(secret)
        return SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(create=self.create)))

    def create(self, **parameters):
        self.requests.append(parameters)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        usage = SimpleNamespace(input_tokens=1000, output_tokens=100, cache_read_input_tokens=0, cache_creation_input_tokens=0, iterations=None)
        return SimpleNamespace(model=parameters["model"], usage=usage, stop_reason="end_turn", content=[SimpleNamespace(type="text", text=json.dumps(answer))])


def refused(status):
    from httpx2 import Request, Response

    kind = {401: anthropic.AuthenticationError, 429: anthropic.RateLimitError}.get(status, anthropic.InternalServerError)
    return kind("refused", response=Response(status, request=Request("POST", "https://api.example")), body=None)


def reader(client, spending, keys=2):
    config = {f"ALBUM_HAVEN_CLAUDE_API_KEY_{slot}": f"key-{slot}" for slot in range(1, keys + 1)}
    return RecordPhotoReader({**config, "ALBUM_HAVEN_APP_DATABASE_URL": "postgresql://test"}, client=client, connect=spending,
                             now=lambda: datetime(2026, 12, 27, tzinfo=timezone.utc))


def test_a_photo_leaves_small_upright_and_without_its_metadata():
    with Image.open(io.BytesIO(prepare_photo(picture()))) as sent:
        assert sent.size == (784, 1568) and not sent.getexif() and "exif" not in sent.info
    with pytest.raises(PhotoUnreadable):
        prepare_photo(b"not a picture")


def test_one_question_with_the_photo_gives_the_printed_facts_and_records_its_cost():
    client, spending = Client(dict(FACTS, barcode="5 000000 000017")), Spending()
    assert reader(client, spending).read(picture()) == dict(FACTS, barcode="5000000000017")
    assert client.secrets == ["key-1"] and len(client.requests) == 1
    image = client.requests[0]["messages"][0]["content"][0]
    assert image["source"]["media_type"] == "image/jpeg"
    row = spending.rows[1]
    assert row["held"] == 0 and Decimal(0) < row["spent"] < Decimal("0.05") and row["calls"] == 1


def test_a_refused_key_gives_way_to_the_next_and_an_unanswered_call_counts_in_full():
    client, spending = Client(refused(401), FACTS), Spending()
    assert reader(client, spending).read(picture())["title"] == "First Record"
    assert client.secrets == ["key-1", "key-2"] and spending.rows[1]["spent"] == 0
    from httpx2 import Request
    client, spending = Client(anthropic.APITimeoutError(request=Request("POST", "https://api.example"))), Spending()
    with pytest.raises(PhotoReadingUnavailable):
        reader(client, spending).read(picture())
    assert spending.rows[1]["held"] == 0 and spending.rows[1]["spent"] > 0 and client.secrets == ["key-1"]


def test_no_key_or_a_full_cap_asks_nothing_and_offers_nothing():
    client, spending = Client(), Spending()
    assert reader(client, spending, keys=0).available() is False
    assert reader(client, spending).available() is True
    spending.rows = {slot: {"held": Decimal(0), "spent": Decimal("199.99"), "calls": 1} for slot in (1, 2)}
    assert reader(client, spending).available() is False
    with pytest.raises(PhotoReadingUnavailable):
        reader(client, spending).read(picture())
    assert client.requests == []


def test_nothing_printed_is_not_a_search():
    with pytest.raises(PhotoUnreadable):
        reader(Client(dict.fromkeys(FACTS, "")), Spending()).read(picture())


def test_the_search_goes_from_barcode_to_number_to_title():
    asked = []

    def get_json(_path, params):
        asked.append({name: value for name, value in params.items() if name not in ("type", "per_page")})
        return {"results": []}

    DiscogsEditions(get_json, configured=True).search_printed(dict(FACTS, barcode="5000000000017"))
    assert asked == [{"barcode": "5000000000017"}, {"catno": "SL 001", "label": "Sample Label"}, {"catno": "SL 001", "artist": "Sample Band"},
                     {"release_title": "First Record", "artist": "Sample Band"}]
