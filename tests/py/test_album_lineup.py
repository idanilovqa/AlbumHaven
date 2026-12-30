"""Whether a band's member is on an album: the album's own lineup decides (Delivery 7). No database."""
from datetime import datetime, timedelta, timezone

import pytest

from music_app.services import album_lineup_postgres as postgres
from music_app.services.album_lineup import by_years, discogs_lineup, member_roles, presences, release_performers
from music_app.services.discogs_release_credits import release_credits
from music_app.services.musicbrainz_client import MusicBrainzClient, name_match_key
from music_app.services.musicbrainz_recordings_client import lookup_release_recordings

NOW = datetime(2026, 12, 24, tzinfo=timezone.utc)


def mbid(number):
    return f"00000000-0000-4000-8000-{number:012d}"


SINGER, OTHER_NAME, NEW_SINGER, DRUMMER, BAND, RELEASE = (mbid(n) for n in range(1, 7))


def member(*, mbids=(SINGER,), names=("Ada Birk",), discogs_ids=(), roles=(),
           spans=({"begin_date": None, "end_date": None, "ended": False},)):
    return {"mbids": set(mbids), "discogs_ids": set(discogs_ids), "names": set(map(name_match_key, names)),
            "roles": set(roles), "spans": list(spans)}


def mates():
    """The singer's two bandmates: credits that name two of a band's members are its lineup."""
    return {NEW_SINGER: member(mbids=(NEW_SINGER,), names=("Nell Orr",), discogs_ids=(601,)),
            DRUMMER: member(mbids=(DRUMMER,), names=("Cole Dunn",), discogs_ids=(502,))}


def answer(person=None, *, performers=None, roles=(), discogs=None, web=None, year=2010, band=None):
    """What is said of ``person`` on one album of a band of three."""
    asked = []
    found = presences(
        {SINGER: person or member(), **(mates() if band is None else band)},
        musicbrainz=None if performers is None else {"ids": set(performers), "roles": set(roles)},
        discogs=lambda: asked.append("discogs") or (None if discogs is None else discogs_lineup(
            [credit if isinstance(credit, dict) else {
                "artist_id": 900 + place, "name": credit, "credited_as": credit, "roles": ["Guitar"],
                "positions": None}
             for place, credit in enumerate(discogs)], tracks=10)),
        web_names=lambda: asked.append("web") or (None if web is None else set(map(name_match_key, web))), year=year)
    answer.asked = asked
    return found[SINGER]


# --- The order of the evidence ----------------------------------------------------------------------------------------

def test_the_releases_performer_credits_decide_before_everything_else():
    assert answer(performers=[SINGER], web=["Someone Else"]) == ("on", "musicbrainz_credits")
    # A membership without an end date does not put the member on an album whose credits are the others'.
    assert answer(performers=[NEW_SINGER, DRUMMER], web=["Ada Birk"]) == ("not_on", "musicbrainz_credits")
    assert answer.asked == [], "credits that decide for everyone ask no other source"


def test_credits_that_name_fewer_than_two_members_are_no_lineup():
    # One credit of the drummer on one track, or of outside players only: who is not named stays open.
    assert answer(performers=[DRUMMER], web=["Ada Birk"]) == ("on", "web_lineup")
    assert answer(performers=[mbid(77), mbid(78)], web=["Ada Birk"]) == ("on", "web_lineup")
    assert answer(performers=[DRUMMER]) == ("unknown", "none")
    assert answer(discogs=["Someone Else", "Cole Dunn"]) == ("unknown", "none")
    # The one who is named is on it all the same.
    assert answer(performers=[SINGER, mbid(77)]) == ("on", "musicbrainz_credits")


# --- A member's own role given to somebody else ---------------------------------------------------------------------

SINGS = {"lead vocals"}


def test_the_only_credit_is_another_singer_so_the_bands_singer_is_not_on_it():
    # MusicBrainz: one vocal credit for the whole release, and it is somebody else's.
    read = release_performers({"relations": [relation(NEW_SINGER)], "media": [{"tracks": [{}] * 10}]})
    assert read["taken_roles"] == ["lead vocals"]
    singer = member(roles=SINGS)
    assert answer(singer, performers=read["performers"], roles=read["taken_roles"], band={}) \
        == ("not_on", "musicbrainz_credits")
    # Discogs, the same: "Lead Vocals" for the whole release.
    credit = {"artist_id": 601, "name": "Nell Orr", "credited_as": "Nell Orr", "roles": ["Lead Vocals"],
              "positions": None}
    assert answer(singer, discogs=[credit], band={}) == ("not_on", "discogs_credits")
    # The member credited under another name of theirs is on it.
    assert answer(member(mbids=(SINGER, OTHER_NAME), roles=SINGS), performers=[OTHER_NAME], roles=SINGS, band={}) \
        == ("on", "musicbrainz_credits")


def test_a_lineup_that_names_the_member_outranks_a_role_given_away():
    # One singer credited on MusicBrainz, perhaps a guest nobody marked; the album's page has the member in it.
    singer = member(roles=SINGS)
    assert answer(singer, performers=[mbid(77)], roles=SINGS, web=["Ada Birk"], band={}) == ("on", "web_lineup")
    assert answer(singer, performers=[mbid(77)], roles=SINGS, discogs=["Ada Birk"], band={}) \
        == ("on", "discogs_credits")
    # A page that does not name the member adds nothing: the credits' answer stands, with its source.
    assert answer(singer, performers=[mbid(77)], roles=SINGS, web=["Someone Else"], band={}) \
        == ("not_on", "musicbrainz_credits")
    # Who also plays the bass, which nobody else is given, is not replaced by a singer.
    assert answer(member(roles={"lead vocals", "bass"}), performers=[mbid(77)], roles=SINGS, band={}) \
        == ("unknown", "none")
    assert answer(member(roles={"lead vocals", "bass"}), performers=[mbid(77)], roles={"lead vocals", "bass"},
                  band={}) == ("not_on", "musicbrainz_credits")


def test_a_guest_singer_on_two_tracks_takes_nobodys_place():
    tracks = [{"recording": {"id": mbid(50 + place), "relations": [relation(NEW_SINGER)] if place < 2 else []}}
              for place in range(10)]
    read = release_performers({"media": [{"tracks": tracks}]})
    assert read["taken_roles"] == [] and read["performers"] == [NEW_SINGER]
    assert answer(member(roles=SINGS), performers=read["performers"], roles=read["taken_roles"], band={}) \
        == ("unknown", "none")
    # Most of the tracks is the role; a guest's or a background credit is not, whatever it covers.
    most = release_performers({"media": [{"tracks": [
        {"recording": {"id": mbid(50 + place), "relations": [relation(NEW_SINGER)] if place < 6 else []}}
        for place in range(10)]}]})
    assert most["taken_roles"] == ["lead vocals"]
    for attributes in (["guest", "lead vocals"], ["background vocals"]):
        assert release_performers({"relations": [relation(NEW_SINGER, "vocal", attributes)]})["taken_roles"] == []
    on_two = {"artist_id": 601, "name": "Nell Orr", "credited_as": "Nell Orr", "roles": ["Vocals"],
              "positions": ["A1", "A2"]}
    assert answer(member(roles=SINGS), discogs=[on_two], band={}) == ("unknown", "none")
    assert answer(member(roles=SINGS), discogs=[{**on_two, "positions": None, "roles": ["Vocals [Guest]"]}],
                  band={}) == ("unknown", "none")


def test_a_second_guitarist_takes_no_guitarists_place():
    read = release_performers({"relations": [relation(mbid(77), "instrument", ["guitar"])]})
    assert read["taken_roles"] == [] and member_roles(["guitar", "background vocals", "original"]) == set()
    assert answer(member(roles=member_roles(["guitar"])), performers=read["performers"],
                  roles=read["taken_roles"], band={}) == ("unknown", "none")


def test_a_membership_that_names_no_role_stays_open():
    assert answer(member(), performers=[NEW_SINGER], roles=SINGS, band={}) == ("unknown", "none")
    assert member_roles([]) == set() and member_roles(["vocals"]) == set()


def test_the_roles_a_band_has_one_of():
    assert member_roles(["Lead Vocals", "guitar"]) == {"lead vocals"}
    assert member_roles(["drums (drum set)"]) == {"drums"} and member_roles(["bass guitar"]) == {"bass"}
    read = release_performers({"relations": [relation(mbid(77), "instrument", ["drums (drum set)"]),
                                             relation(mbid(78), "instrument", ["bass guitar", "piano"])]})
    assert read["taken_roles"] == ["bass", "drums", "keyboards"]


def test_keyboards_are_a_members_own_only_when_the_band_has_one_keyboard_player():
    keys = lambda person: {"person": person, "attributes": [["keyboard"]], "spans": []}  # noqa: E731
    one = postgres._members(Stored(album=None, members=[keys(SINGER), {**keys(DRUMMER), "attributes": [["drums"]]}],
                                   same_person=[NAMES[0], NAMES[2]]), BAND)
    assert (one[SINGER]["roles"], one[DRUMMER]["roles"]) == ({"keyboards"}, {"drums"})
    two = postgres._members(Stored(album=None, members=[keys(SINGER), keys(DRUMMER)], same_person=[NAMES[0], NAMES[2]]), BAND)
    assert (two[SINGER]["roles"], two[DRUMMER]["roles"]) == (set(), set())


def test_discogs_credits_decide_when_musicbrainz_gives_no_lineup():
    assert answer(discogs=["Ada Birk"], web=["Someone Else"]) == ("on", "discogs_credits")
    assert answer(discogs=["Nell Orr", "Cole Dunn"], web=["Ada Birk"]) == ("not_on", "discogs_credits")
    assert answer.asked == ["discogs"]


def test_a_web_pages_lineup_decides_next():
    assert answer(web=["ADA BIRK", "Cole Dunn"]) == ("on", "web_lineup")
    assert answer(web=["Cole Dunn"]) == ("not_on", "web_lineup")


def test_the_years_of_the_membership_decide_only_when_no_lineup_is_given():
    stint = member(spans=[{"begin_date": "1992", "end_date": "2002", "ended": True}])
    assert answer(stint, year=1998) == ("on", "membership_years")
    assert answer(stint, year=2006) == ("not_on", "membership_years")
    assert answer(stint, year=1990) == ("not_on", "membership_years")


def test_nothing_known_is_shown_as_unknown_and_never_guessed():
    assert answer() == ("unknown", "none")
    assert answer(member(spans=[{"begin_date": "1992", "end_date": "2002", "ended": True}]), year=None) \
        == ("unknown", "none")


def test_a_credit_under_another_name_of_the_person_counts():
    person = member(mbids=(SINGER, OTHER_NAME), names=("Ada Birk", "A. B. Stage"))
    assert answer(person, performers=[OTHER_NAME]) == ("on", "musicbrainz_credits")
    assert answer(person, web=["a. b. stage"]) == ("on", "web_lineup")
    assert answer(person, discogs=["A. B. Stage"]) == ("on", "discogs_credits")


@pytest.mark.parametrize("spans,year,expected", [
    ([{"begin_date": "1999", "end_date": "2003", "ended": True},
      {"begin_date": "2009-04-16", "end_date": None, "ended": False}], 2014, "on"),
    ([{"begin_date": "1999", "end_date": "2003", "ended": True},
      {"begin_date": "2009-04-16", "end_date": None, "ended": False}], 2006, "not_on"),
    # The year a member left is still theirs.
    ([{"begin_date": "1992", "end_date": "2002", "ended": True}], 2002, "on"),
    # Ended, nobody says when: after the beginning it is open.
    ([{"begin_date": "1997", "end_date": None, "ended": True}], 2001, None),
    ([{"begin_date": "1997", "end_date": None, "ended": True}], 1995, "not_on"),
    ([{"begin_date": None, "end_date": "2002", "ended": True}], 2005, "not_on"),
    ([{"begin_date": None, "end_date": "2002", "ended": True}], 1999, None),
    ([{"begin_date": None, "end_date": None, "ended": False}], 2010, None),
    ([], 2010, None),
])
def test_what_the_years_say(spans, year, expected):
    assert by_years(year, spans) == expected


def test_a_discogs_release_names_its_performers_by_id_or_by_the_credited_name():
    # A stored release as Delivery 4 keeps it, read by its own reader.
    release = {"extraartists": [{"id": 501, "name": "Ada Birk (2)", "anv": "A. Birk", "role": "Lead Vocals"},
                                {"id": 503, "name": "Pat Desk", "role": "Producer, Mixed By"},
                                {"id": 504, "name": "Ink Studio", "role": "Artwork [Cover]"}],
               "tracks": [{"position": "A1", "extraartists": []},
                          {"position": "A2", "extraartists": [{"id": 502, "name": "Cole Dunn",
                                                               "role": "Drums, Written-By"}]}]}
    credits = release_credits(release)
    assert discogs_lineup(credits, tracks=2) == {"ids": {501, 502}, "roles": {"lead vocals"}, "names": {
        name_match_key("Ada Birk"), name_match_key("A. Birk"), name_match_key("Cole Dunn")}}
    assert discogs_lineup(release_credits({"extraartists": release["extraartists"][1:]}), tracks=2) is None
    assert discogs_lineup([], tracks=0) is None
    # Who directed the art or wrote the notes is in no lineup; "Vocals [Cover]" is a singer.
    off_stage = [{"id": place, "name": f"Person {place}", "role": role} for place, role in enumerate(
        ["Art Direction", "Sleeve Notes", "Compiled By", "Graphics", "Other [Thanks]", "Research", "Supervised By"], 1)]
    assert discogs_lineup(release_credits({"extraartists": off_stage}), tracks=0) is None
    assert discogs_lineup(release_credits({"extraartists": [{"id": 9, "name": "Ada Birk", "role": "Vocals [Cover]"}]}),
                          tracks=0) \
        == {"ids": {9}, "names": {name_match_key("Ada Birk")}, "roles": {"lead vocals"}}
    # The id finds a member credited under a spelling of their own; the name finds one without an id; the
    # producer is in no lineup.
    assert answer(member(names=("Somebody",), discogs_ids=(501,)), discogs=credits) == ("on", "discogs_credits")
    assert answer(member(), discogs=credits) == ("on", "discogs_credits")
    band = {NEW_SINGER: member(mbids=(NEW_SINGER,), discogs_ids=(501,)), **{DRUMMER: mates()[DRUMMER]}}
    assert answer(member(names=("Pat Desk",), discogs_ids=(503,)), discogs=credits, band=band) \
        == ("not_on", "discogs_credits")
    assert answer(member(), discogs=release_credits({"extraartists": release["extraartists"][1:]}),
                  web=["Ada Birk"]) == ("on", "web_lineup")


# --- Reading a release ------------------------------------------------------------------------------------------------

def relation(person, kind="vocal", attributes=()):
    return {"type": kind, "direction": "backward", "artist": {"id": person, "name": "x"},
            "attributes": list(attributes)}


def client(payload):
    asked = []

    def get_json(url, _agent):
        asked.append(url)
        return payload, {"status": 200 if payload else 503}

    return MusicBrainzClient(base_url="http://mirror.invalid/ws/2", user_agent="test", get_json=get_json), asked


PAYLOAD = {"id": RELEASE, "relations": [
    relation(SINGER), relation(mbid(40), "producer"), relation(mbid(41), "instrument", ["guest", "violin"])],
    "media": [{"position": 1, "tracks": [
        {"title": "One", "recording": {"id": mbid(50), "title": "One", "relations": [
            relation(DRUMMER, "instrument", ["drums (drum set)"]), relation(SINGER, "vocal", ["lead vocals"])]}},
        {"title": "Two", "recording": {"id": mbid(51), "title": "Two", "relations": [relation(DRUMMER, "instrument")]}}]}]}


def test_a_releases_performers_are_its_own_and_its_recordings_credits():
    found = release_performers(PAYLOAD)
    assert found["lineup_credits"] == 4
    assert found["performers"] == [SINGER, mbid(41), DRUMMER]


def test_only_guests_credited_is_no_lineup():
    assert release_performers({"relations": [relation(mbid(41), "instrument", ["guest"])]}) \
        == {"performers": [mbid(41)], "lineup_credits": 0, "taken_roles": []}
    assert release_performers({}) == {"performers": [], "lineup_credits": 0, "taken_roles": []}


def test_the_track_identity_readers_one_request_hands_the_performers_over():
    musicbrainz, asked = client(PAYLOAD)
    answer = lookup_release_recordings(musicbrainz, RELEASE)
    assert len(asked) == 1 and "recording-level-rels" in asked[0] and "artist-rels" in asked[0]
    assert answer["classification"] == "complete" and len(answer["tracks"]) == 2
    assert answer["lineup_credits"] == 4 and set(answer["performers"]) == {SINGER, mbid(41), DRUMMER}


def test_storing_a_read_release_stores_its_performers_in_the_same_transaction():
    from datetime import datetime, timezone

    from music_app.services import track_identity_postgres

    statements = []

    class Connection:
        def execute(self, sql, params=None):
            statements.append((" ".join(sql.split()), params))
            return self

        def fetchall(self):
            return []

    answer = {"release_mbid": RELEASE, "tracks": [], "performers": [SINGER], "lineup_credits": 1,
              "taken_roles": ["lead vocals"]}
    track_identity_postgres._store_found(Connection(), answer, datetime(2026, 12, 24, tzinfo=timezone.utc))
    stored = [params for sql, params in statements if "musicbrainz_release_performer_reads" in sql]
    assert len(stored) == 1 and stored[0]["artists"] == [SINGER] and stored[0]["lineup_credits"] == 1
    assert stored[0]["taken_roles"] == ["lead vocals"]
    # An answer that is no release read (a recording looked up alone) stores none.
    statements.clear()
    track_identity_postgres._store_found(Connection(), {"recordings": []}, datetime(2026, 12, 24, tzinfo=timezone.utc))
    assert not [sql for sql, _params in statements if "performer" in sql]


# --- One album, from stored rows --------------------------------------------------------------------------------------

class Stored:
    """A connection that answers the album's keyed reads from what a test stored."""

    def __init__(self, *, album, members, same_person=(), performers=(), web=(), discogs=None):
        self.answers = {postgres._ALBUM: [album] if album else [], postgres._MEMBERS: list(members),
                        postgres._DISCOGS_RELEASE: [discogs] if discogs else [],
                        postgres._SAME_PERSON: list(same_person), postgres._WEB_LINEUPS: [{"lineup": page} for page in web]}
        self.performers = [{"artist_mbid": person} for person in performers]
        self.statements, self.written = [], None

    def execute(self, sql, params=None):
        self.statements.append(sql)
        if sql == postgres._STORE:
            self.written = dict(zip(params["members"], zip(params["states"], params["sources"])))
            rows = []
        else:
            rows = self.performers if "musicbrainz_release_performers" in sql else self.answers[sql]
        return type("Rows", (), {"fetchall": lambda _self: rows, "fetchone": lambda _self: rows[0] if rows else None})()


def stint(person, begin=None, end=None, ended=False, roles=()):
    return {"person": person, "attributes": [list(roles)],
            "spans": [{"begin_date": begin, "end_date": end, "ended": ended}]}


def named(person, name, own=None):
    return {"person": person, "mbid": own or person, "name": name, "native_name": None, "discogs_artist_id": None}


def keep(**stored):
    connection = Stored(**stored)
    postgres.keep_album(connection, library_id=1, album_key="album")
    return connection


def album(*, year=2010, lineup_credits=0, taken_roles=()):
    return {"year": year, "release_mbid": RELEASE, "lineup_credits": lineup_credits,
            "taken_roles": list(taken_roles), "band": BAND}


TRIO = [stint(SINGER), stint(NEW_SINGER, "2008"), stint(DRUMMER)]
NAMES = [named(SINGER, "Ada Birk"), named(NEW_SINGER, "Nell Orr"), {**named(DRUMMER, "Cole Dunn"),
                                                                     "discogs_artist_id": 502}]


def test_an_albums_members_are_answered_from_its_own_credits_by_a_few_keyed_reads():
    kept = keep(album=album(lineup_credits=3), members=TRIO, same_person=NAMES,
                performers=[NEW_SINGER, DRUMMER], web=[[{"name": "Ada Birk", "role": "vocals"}]])
    assert kept.written == {SINGER: ("not_on", "musicbrainz_credits"), NEW_SINGER: ("on", "musicbrainz_credits"),
                            DRUMMER: ("on", "musicbrainz_credits")}
    # The album, the band's members and their names, the performers, the write: no other source is read.
    assert len(kept.statements) == 5


def test_a_band_read_for_one_album_of_a_step_is_not_read_again_for_the_next():
    connection, bands = Stored(album=album(), members=TRIO, same_person=NAMES), {}
    for key in ("first", "second"):
        postgres.keep_album(connection, library_id=1, album_key=key, bands=bands)
    assert connection.statements.count(postgres._MEMBERS) == 1 and connection.statements.count(postgres._ALBUM) == 2


def test_a_release_without_a_lineup_leaves_the_answer_to_the_web_page_then_to_the_years():
    members = [stint(SINGER), stint(DRUMMER, "2001", "2005", True)]
    names = [named(SINGER, "Ada Birk"), named(DRUMMER, "Cole Dunn")]
    # The release credits guests only (no lineup credit), so its performers are not even read.
    by_web = keep(album=album(), members=members, same_person=names, performers=[DRUMMER],
                  web=[[{"name": "Cole Dunn", "role": "drums"}]])
    assert by_web.written == {SINGER: ("not_on", "web_lineup"), DRUMMER: ("on", "web_lineup")}
    by_years_only = keep(album=album(), members=members, same_person=names)
    assert by_years_only.written == {SINGER: ("unknown", "none"), DRUMMER: ("not_on", "membership_years")}


def test_the_albums_discogs_release_answers_before_a_web_page():
    kept = keep(album=album(), members=TRIO, same_person=NAMES, web=[[{"name": "Ada Birk", "role": "vocals"}]],
                discogs={"extraartists": [{"id": 502, "name": "C. Dunn", "role": "Drums"},
                                          {"id": 8, "name": "Nell Orr", "role": "Vocals"}], "tracks": []})
    assert kept.written == {SINGER: ("not_on", "discogs_credits"), NEW_SINGER: ("on", "discogs_credits"),
                            DRUMMER: ("on", "discogs_credits")}
    assert postgres._WEB_LINEUPS not in kept.statements
    # A release that credits only who produced it says nothing: the page answers.
    by_page = keep(album=album(), members=TRIO[:1], same_person=NAMES[:1],
                   web=[[{"name": "Ada Birk", "role": "vocals"}]],
                   discogs={"extraartists": [{"id": 7, "name": "Pat Desk", "role": "Producer"}], "tracks": []})
    assert by_page.written == {SINGER: ("on", "web_lineup")}


def test_another_name_of_the_person_on_the_album_is_the_person():
    kept = keep(album=album(lineup_credits=1), members=[stint(SINGER)],
                same_person=[named(SINGER, "Ada Birk"), named(SINGER, "A. B. Stage", own=OTHER_NAME)],
                performers=[OTHER_NAME])
    assert kept.written == {SINGER: ("on", "musicbrainz_credits")}
    by_name = keep(album=album(), members=[stint(SINGER)],
                   same_person=[named(SINGER, "Ada Birk"), named(SINGER, "A. B. Stage", own=OTHER_NAME)],
                   web=[[{"name": "A. B. Stage", "role": None}]])
    assert by_name.written == {SINGER: ("on", "web_lineup")}


def test_an_album_of_no_known_band_keeps_no_rows_and_reads_nothing_more():
    solo = keep(album={"year": 2010, "release_mbid": None, "lineup_credits": 0, "band": None}, members=[])
    assert solo.written == {} and solo.statements == [postgres._ALBUM, postgres._STORE]
    gone = keep(album=None, members=[])
    assert gone.written == {} and gone.statements == [postgres._ALBUM, postgres._STORE]


class Lane(Stored):
    """A worker's connection: three albums wait, and the second cannot be worked out."""

    def __init__(self, fill, **stored):
        super().__init__(**stored)
        self.fill, self.kept, self.again, self.depth, self.undone, self.attempts = fill, [], None, 0, [], 0

    def __enter__(self):
        self.depth += 1
        return self

    def __exit__(self, kind, *_error):
        self.depth -= 1
        if kind is not None and self.depth:
            self.undone.append(self.kept.pop())
        return False

    def transaction(self):
        return self

    def execute(self, sql, params=None):
        if sql == postgres._CLAIM_ALBUMS:
            return type("Rows", (), {"fetchall": lambda _self: [
                {"library_id": 1, "album_key": key, "attempts": self.attempts}
                for key in ("first", "broken", "third")]})()
        if sql == postgres._FILL_PROGRESS:
            return type("Rows", (), {"fetchone": lambda _self: dict(self.fill)})()
        if sql == postgres._QUEUE_AGAIN:
            self.again = params
            return None
        if sql == postgres._STORE:
            self.kept.append(params["album_key"])
            if params["album_key"] == "broken":
                raise RuntimeError("cannot be stored")
        return super().execute(sql, params)


def test_an_album_that_cannot_be_worked_out_waits_behind_the_others_and_costs_them_nothing(monkeypatch):
    lanes = []

    def connect(_url):
        lanes.append(Lane({"total": 100, "waiting": 40}, album=album(), members=TRIO, same_person=NAMES))
        return lanes[-1]

    monkeypatch.setattr(postgres, "PROGRESS_EVERY_SECONDS", 0.0)
    step = postgres.AlbumMemberPresence({}, connect=connect)
    assert step.process_next(worker_id="w") == {"processed": True, "state": "succeeded",
                                               "job_kind": "album_member_presence"}
    assert lanes[0].kept == ["first", "third"] and lanes[0].undone == ["broken"]
    assert lanes[0].again == {"libraries": [1], "albums": ["broken"], "attempts": [1]}, \
        "the broken album itself is queued again"
    # After a few attempts it is left as it was, until its evidence changes again.
    lanes.clear()
    monkeypatch.setattr(Lane, "__init__", lambda self, fill, _init=Lane.__init__, **stored: (
        _init(self, fill, **stored), setattr(self, "attempts", postgres.MAX_ATTEMPTS - 1))[0])
    step.process_next(worker_id="w")
    assert lanes[0].kept == ["first", "third"] and lanes[0].again is None


def test_the_first_fill_reports_its_progress_now_and_then_and_closes(monkeypatch):
    fill, reported, clock = {"total": 100, "waiting": 40}, [], [1000.0]
    monkeypatch.setattr(postgres.time, "monotonic", lambda: clock[0])
    step = postgres.AlbumMemberPresence(
        {}, connect=lambda _url: Lane(fill, album=album(), members=TRIO, same_person=NAMES), progress=reported.append)
    step.process_next(worker_id="w")
    assert reported == [{"album_lineup_fill_in_progress": True, "album_lineup_fill_checked": 60,
                         "album_lineup_fill_total": 100}]
    step.process_next(worker_id="w")
    assert len(reported) == 1, "the count over the waiting albums is not read after every step"
    clock[0] += postgres.PROGRESS_EVERY_SECONDS
    fill["waiting"] = 0
    step.process_next(worker_id="w")
    assert reported[-1] == {"album_lineup_fill_in_progress": False, "album_lineup_fill_checked": 0,
                            "album_lineup_fill_total": 0}
    clock[0] += postgres.PROGRESS_EVERY_SECONDS
    step.process_next(worker_id="w")
    assert len(reported) == 2, "a closed fill is not read again"
