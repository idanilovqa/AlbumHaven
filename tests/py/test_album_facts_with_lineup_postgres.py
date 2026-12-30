"""One read of a release stores its performers (0625/0626) and its facts (0725) in one transaction, both right."""
from music_app.services.album_details_facts import FACTS_VERSION, release_facts
from music_app.services.album_lineup import release_performers
from tests.py.musicbrainz_songs_mirror import mbid, release_id
from tests.py.test_album_details_facts_postgres import credited, facts, matched
from tests.py.test_track_identity_postgres import library  # noqa: F401

SINGER, PRODUCER, CELLIST = mbid("9", 4), mbid("9", 2), mbid("9", 3)


def entity():
    given = credited(1)
    for track in given["media"][0]["tracks"]:
        track["recording"].setdefault("relations", []).insert(0, {
            "target-type": "artist", "type": "vocal", "attributes": ["lead vocals"], "artist": {"id": SINGER, "name": "Tomas Vale"}})
    return given


def test_what_the_read_gives():
    assert release_performers(entity()) == {
        "performers": [{"mbid": SINGER, "guest": False, "tracks": None}, {"mbid": CELLIST, "guest": True, "tracks": 1}],
        "lineup_credits": 2, "taken_roles": ["lead vocals"]}


def test_one_read_stores_performers_and_facts_together(library):  # noqa: F811
    matched(library, "harbour", 1)
    library.mirror.add("release", entity())
    library.settle()
    assert library.mirror.requests == [f"release/{release_id(1)}"], "one request"
    performers = library.query("select artist_mbid::text as mbid, guest, track_count, xmin::text as tx"
                               " from integration.musicbrainz_release_performers where release_mbid = %s order by guest", release_id(1))
    [read] = library.query("select lineup_credits, taken_roles, read_at, xmin::text as tx"
                           " from integration.musicbrainz_release_performer_reads where release_mbid = %s", release_id(1))
    [kept] = library.query("select labels, rights, places, credits, media_tracks, facts_version, read_at, xmin::text as tx"
                           " from integration.musicbrainz_release_facts where release_mbid = %s", release_id(1))
    assert [(r["mbid"], r["guest"], r["track_count"]) for r in performers] == [(SINGER, False, None), (CELLIST, True, 1)]
    assert (read["lineup_credits"], list(read["taken_roles"])) == (2, ["lead vocals"])
    wanted = release_facts(entity())
    assert {name: kept[name] for name in wanted} == wanted and kept["facts_version"] == FACTS_VERSION
    assert {(c["mbid"], c["name"], c["guest"]) for c in kept["credits"]} == {
        (SINGER, "Tomas Vale", False), (CELLIST, "Yusuf Arden", True), (PRODUCER, "Lena Frost", False)}
    assert kept["labels"] == [{"name": "Tidewater Records", "number": "TWR 021"}]
    assert kept["read_at"] == read["read_at"]
    assert {r["tx"] for r in performers} | {read["tx"], kept["tx"]} == {kept["tx"]}, "one transaction"
    shown = facts(library, "harbour")
    assert [(i["name"], i["roles"]) for i in shown["lineup"]] == [("Tomas Vale", "vocals")] and [(i["name"], i["roles"], i["on"]) for i in shown["guests"]] == [("Yusuf Arden", "cello", "track 2")]
