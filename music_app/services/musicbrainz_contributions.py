"""What one contribution would send to MusicBrainz, value by value with its evidence (MusicBrainz Delivery 8).

Pure: ``build_draft`` takes what ``musicbrainz_contributions_postgres`` read and returns what the review dialog shows.
Nothing is sent from here. A value is "on" (sent unless the user turns it off) when MusicBrainz or Discogs states it,
the files were measured, the user decided it, or two independent sources agree. A value only the files' tags or only
one web page give is off and says so. A tag's correction, also one still waiting in the Edits Queue, takes its place.
A page's own words (notes, reviews) are never a value.

A draft: ``{"mode", "form" or "page", "fields", "notes"}``. ``mode`` is "form" (the page is opened filled in) or "copy"
(it has no known way in: it is opened as it is and the values are copied by hand). A field: ``{"key", "label",
"value", "current", "sources", "on", "weak", "others", "problem", "required", "needs", "item", "inputs"}``; ``inputs``
are form fields, ``item`` the list entry a ``{}`` in their names stands for, ``needs`` the key of a field this one
cannot go without, ``problem`` why the value cannot be sent at all.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence

from music_app.services import musicbrainz_seeding as seeding
from music_app.services.country_names import COUNTRY_NAMES
from music_app.services.discogs_edition_display import label_key, names_no_label
from music_app.services.discogs_edition_scoring import _country_code as country_code
from music_app.services.discogs_edition_scoring import joined_tracks
from music_app.services.discogs_metadata import artist_name
from music_app.services.musicbrainz_album_credit_match import VARIOUS_ARTISTS_MBID
from music_app.services.musicbrainz_evidence import fold

# A membership Discogs states and MusicBrainz lacks: an entry of Problematic Files, no row of the editor's list.
RELATIONSHIP_KIND = "artist_relationship"
DISCOGS_KINDS = frozenset({"discogs_missing", "discogs_facts"})
_SAME_LENGTH_MS = 2000
# A single file this long is taken for a whole album, not a song.
_LONG_FILE_MS = 20 * 60 * 1000
# Copies of one song differ by a few seconds at most; a file of the whole album is as long as its songs, within 5 %.
_COPY_MS = 5000
_WHOLE_ALBUM_SHARE = 0.05
_MOST_NAMES = 30
_VARIOUS = frozenset({"va", "v a", "various", "various artist", "various artists"})
_FACT_LABELS = {"date": "Date", "label": "Label", "catalogue_number": "Catalogue number", "length": "Length",
                "person": "Credit", "country": "Country", "begin": "Began", "end": "Ended", "member": "Member"}

Json = dict[str, object]


# --- Evidence ------------------------------------------------------------------------------------------------------

def _discogs(kind: str, entity_id: object) -> Json:
    return {"kind": "discogs", "name": "Discogs", "url": f"https://www.discogs.com/{kind}/{entity_id}"}


def _musicbrainz(kind: str, mbid: object) -> Json:
    return {"kind": "musicbrainz", "name": "MusicBrainz", "url": seeding.page_url(kind, mbid)}


def _web(fact: Mapping[str, object]) -> Json:
    return {"kind": "web", "name": str(fact["site"]), "url": str(fact["url"])}


TAGS: Json = {"kind": "tags", "name": "The files' tags"}
# A corrected value stands in for the tag. It may come from the very release or page it would be compared with, so it
# never confirms another source.
CORRECTED: Json = {"kind": "corrected", "name": "Corrected tags"}
MEASURED: Json = {"kind": "measured", "name": "The files' lengths"}


def _chosen(album: Mapping[str, object]) -> Json:
    """The source of a value set in the app: by the user reading the review, or by another of the library."""
    return {"kind": "owner", "name": "Set by you" if album.get("type_mine") else "Set in this library"}


def _weakness(sources: Sequence[Mapping[str, object]]) -> str | None:
    """Why the sources are not enough to send a value unasked."""
    if any(source["kind"] in {"discogs", "musicbrainz", "measured", "owner"} for source in sources) \
            or len({source["name"] for source in sources}) > 1:
        return None
    return {"tags": "Only the files' tags say this.", "corrected": "Only the corrected tags say this."}.get(
        str(sources[0]["kind"]) if sources else "", "Only one web page says this.")


def _own(corrected: object) -> Json:
    return CORRECTED if corrected else TAGS


def _field(key: str, label: str, value: object, sources: Sequence[Json], *, weak: str | None = None,
           inputs: Iterable[tuple[str, object]] = (), form: Mapping[str, str] | None = None, **more: object) -> Json:
    problem, reason, sent = more.pop("problem", None), weak or _weakness(sources), []
    if form and not problem:
        try:
            sent = seeding.checked_inputs(form, inputs)
        except seeding.UnsendableValue:
            problem = "It holds a file path or characters a form cannot take. Correct the tags first."
    return {"key": key, "label": label, "value": value, "current": None, "sources": list(sources), "weak": reason,
            "on": reason is None and not problem, "others": [], "problem": problem, "required": False, "needs": None,
            "item": None, **more, "inputs": sent}


def _settled(candidates: Iterable[tuple[object, Json]],
             same: Callable[[object, object], bool] = lambda left, right: fold(left) == fold(right),
             ) -> tuple[object, list[Json], list[Json]] | None:
    """The first source's value (Discogs before pages before tags), every source that agrees, and what others say."""
    said = [(value, source) for value, source in candidates if value not in (None, "")]
    if not said:
        return None
    best = said[0][0]
    return best, [source for place, (value, source) in enumerate(said)
                  if same(value, best) and (place == 0 or source is not CORRECTED)], [
        {"value": str(value), "source": source["name"]} for value, source in said if not same(value, best)]


def _same_date(left: object, right: object) -> bool:
    shorter, longer = sorted((str(left), str(right)), key=len)
    return longer.startswith(shorter)


def _facts(facts: Iterable[Mapping[str, object]], field: str) -> list[tuple[object, Json]]:
    return [(fact["value"], _web(fact)) for fact in facts if fact["field"] == field and not fact.get("track_number")]


def _length(milliseconds: object) -> str:
    seconds = round(int(milliseconds) / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


# --- Tracklists ----------------------------------------------------------------------------------------------------

def one_copy(tracks: Sequence[Json]) -> list[Json]:
    """The album's songs from one copy of it. Files at one disc and track place with the same title and lengths
    within a few seconds are copies of one song: the first is kept. A long file as long as the songs beside it
    together is the whole album again and is left out. Files that disagree at a place leave the list as it is."""
    def place(track):
        return track["disc"] or 1, track["tag_number"]

    songs = list(tracks)
    whole = [track for track in songs if (track["length"] or 0) >= _LONG_FILE_MS]
    # A numbered file at a place of its own is a long song.
    if len(whole) == 1 and len({place(track) for track in songs if track is not whole[0]}) > 1 and (
            not whole[0]["tag_number"] or any(place(track) == place(whole[0]) for track in songs if track is not whole[0])):
        beside = sum({place(track): track["length"] or 0 for track in songs if track is not whole[0]}.values())
        if abs(whole[0]["length"] - beside) <= _WHOLE_ALBUM_SHARE * beside:
            songs = [track for track in songs if track is not whole[0]]
    kept: dict[object, Json] = {}
    for track in songs:
        song = kept.setdefault(place(track), track)
        if song is not track and (fold(track["title"]) != fold(song["title"]) or not track["tag_number"] or abs(
                (track["length"] or 0) - (song["length"] or 0)) > _COPY_MS):
            return songs
    return list(kept.values())


def _files_discs(album: Mapping[str, object]) -> list[list[Json]]:
    discs: dict[int, list[Json]] = {}
    for track in sorted(album["tracks"], key=lambda item: (item["disc"] or 1, item["number"] or 0)):
        discs.setdefault(track["disc"] or 1, []).append(
            {"number": None, "title": track["title"], "length": track["length"],
             "corrected": track.get("title_corrected"), "artist_corrected": track.get("artist_corrected"),
             "artists": [{"name": track["artist"]}] if track["artist"] else []})
    return list(discs.values())


def _holds_songs(context: Mapping[str, object]) -> bool:
    """Whether a file here holds several songs that are not listed as tracks of their own (no CUE sheet names them
    yet): the matcher said so, or the album is one file too long for a song, unless it is listed as one long piece."""
    tracks, release, discogs = context["album"]["tracks"], context["release"], context["discogs"]
    listed = sum(len(medium.get("tracks") or []) for medium in (release or {}).get("media") or []) \
        or len((discogs or {}).get("tracks") or [])
    said = {"whole_release_in_one_file", "release_in_several_files"} & set(context.get("signals") or [])
    long_file = len(tracks) == 1 and (tracks[0]["length"] or 0) >= _LONG_FILE_MS and listed != 1
    return long_file or bool(said) and len(tracks) < listed


def _page_discs(page: Mapping[str, object]) -> list[list[Json]]:
    discs: dict[int, list[Json]] = {}
    for track in page["tracks"]:
        discs.setdefault(int(track.get("disc") or 1), []).append(
            {"number": None, "title": str(track.get("title") or "").strip(), "length": track.get("length"), "artists": []})
    return [discs[disc] for disc in sorted(discs)]


def _discogs_discs(release: Mapping[str, object], file_count: int) -> list[list[Json]]:
    """The Discogs tracklist by medium. Parts of one song are one track where the files have it as one; a record's
    sides are its discs ("C2" is on the second)."""
    tracks = list(release["tracks"] or [])
    if len(tracks) != file_count:
        joined = joined_tracks(tracks)
        tracks = joined if joined and len(joined) == file_count else tracks
    sides = [re.fullmatch(r"([A-Z])\d*", str(track.get("position") or "").strip()) for track in tracks]
    media = sum(int(item.get("qty") or 1) for item in release["formats"] or []
                if str(item.get("name") or "").casefold() not in seeding.CONTAINERS)
    places = [(ord(side.group(1)) - ord("A")) // 2 + 1 for side in sides] if tracks and all(sides) else None
    if places is None or len(set(places)) != media:
        places = [int(track.get("disc") or 1) for track in tracks]
    discs: dict[int, list[Json]] = {}
    for place, side, track in zip(places, sides, tracks):
        discs.setdefault(place, []).append({
            "number": track.get("position") if side else None, "title": str(track.get("title") or "").strip(),
            "length": track.get("length"),
            "artists": _discogs_credit(track.get("artists")) if track.get("artists") else []})
    return [discs[place] for place in sorted(discs)]


def _discogs_credit(artists: Iterable[Mapping[str, object]]) -> list[Json]:
    credit = []
    for artist in artists or []:
        join = str(artist.get("join") or "").strip()
        credit.append({"name": str(artist.get("anv") or artist["name"]),
                       "join": f"{join} " if join == "," else f" {join} " if join else ""})
    if credit:
        credit[-1]["join"] = ""
    return credit


def _credit_text(credit: Iterable[Mapping[str, object]]) -> str:
    return "".join(f"{artist['name']}{artist.get('join') or artist.get('join_phrase') or ''}" for artist in credit)


def _identified(credit: list[Json], artist: Mapping[str, object] | None) -> list[Json]:
    """The credit with the MBIDs known here: the album artist's own, and "Various Artists"."""
    known = {}
    if artist and artist.get("mbid"):
        names = (artist.get("tag_name") or artist["name"], artist.get("canonical_name"))
        known = {fold(name): artist["mbid"] for name in names if name}
    return [{**item, "name": seeding.VARIOUS_ARTISTS_NAME, "mbid": VARIOUS_ARTISTS_MBID} if fold(item["name"]) in _VARIOUS
            else {**item, "mbid": known.get(fold(item["name"]))} for item in credit]


def _track_fields(context: Mapping[str, object]) -> list[Json]:
    form, album, discogs = seeding.RELEASE_FORM, context["album"], context["discogs"]
    files, holds_songs = _files_discs(album), _holds_songs(context)
    source, discs, formats, weak = TAGS, files, [None] * len(files), None
    if discogs and discogs["tracks"]:
        source = _discogs("release", discogs["id"])
        discs = _discogs_discs(discogs, 0 if holds_songs else len(album["tracks"]))
        formats = seeding.medium_formats(discogs["formats"], len(discs))
    elif holds_songs:
        page = next((page for page in context["pages"] if page["proves_album"] and len(page.get("tracks") or []) > 1), None)
        if page:
            source, discs = _web(page), _page_discs(page)
            formats = [None] * len(discs)
        else:
            weak = "This is one long file. If it holds several songs, list them on MusicBrainz's page instead."
    fields = []
    for place, tracks in enumerate(discs):
        name, key, prefix = f"Disc {place + 1}", f"disc-{place + 1}", f"mediums.{seeding.PLACE}"
        more = {"form": form, "item": key}
        mine = files[place] if place < len(files) and len(files[place]) == len(tracks) else []
        untitled = [number for number, track in enumerate(tracks, 1) if not track["title"]]
        own_titles = _own(any(track["corrected"] for track in (tracks if source is TAGS else mine)))
        agrees = source is not TAGS and mine and own_titles is TAGS and all(
            fold(track["title"]) == fold(own["title"]) for track, own in zip(tracks, mine))
        titles = [f"{track['number'] or number}. {track['title'] or '(no title)'}" for number, track in enumerate(tracks, 1)]
        fields.append(_field(
            f"{key}-titles", f"{name}: tracks", titles,
            [own_titles if source is TAGS else source, *([TAGS] if agrees else [])], weak=weak,
            problem=f"Track {untitled[0]} has no title." if untitled else None,
            others=[{"value": f"{number}. {own['title']}", "source": _own(own["corrected"])["name"]}
                    for number, (track, own) in enumerate(zip(tracks, mine), 1)
                    if source is not TAGS and own["title"] and fold(track["title"]) != fold(own["title"])],
            inputs=[(f"{prefix}.track.{number}.{part}", track[part_of]) for number, track in enumerate(tracks)
                    for part, part_of in (("name", "title"), ("number", "number"))], **more))
        needs = {"needs": f"{key}-titles", **more}
        if formats[place]:
            fields.append(_field(f"{key}-format", f"{name}: format", formats[place], [source],
                                 inputs=[(f"{prefix}.format", formats[place])], **needs))
        lengths, measured = [track["length"] for track in tracks], [track["length"] for track in mine]
        length_source = source if source is not TAGS and all(lengths) else MEASURED
        if length_source is MEASURED:
            lengths = measured or (lengths if source is TAGS else [])
        if any(lengths):
            confirmed = length_source is not MEASURED and measured and all(
                own and abs(own - given) <= _SAME_LENGTH_MS for own, given in zip(measured, lengths))
            fields.append(_field(
                f"{key}-lengths", f"{name}: lengths", [_length(value) if value else "?" for value in lengths],
                [length_source, *([MEASURED] if confirmed else [])], weak=weak,
                inputs=[(f"{prefix}.track.{number}.length", value) for number, value in enumerate(lengths)], **needs))
        fields += _track_artist_fields(name, key, prefix, tracks, source, context, needs)
    return fields


def _track_artist_fields(name, key, prefix, tracks, source, context, needs) -> list[Json]:
    """A disc's track artists, where one differs from the album's."""
    credits = [_identified(track["artists"], context["artist"]) for track in tracks]
    album_artist = fold((context["artist"] or {}).get("name"))
    if not any(credit and fold(_credit_text(credit)) != album_artist for credit in credits):
        return []
    return [_field(
        f"{key}-artists", f"{name}: track artists",
        [f"{number}. {_credit_text(credit) or '(the album artist)'}" for number, credit in enumerate(credits, 1)],
        [_own(any(track["artist_corrected"] for track in tracks)) if source is TAGS else source],
        inputs=[pair for number, credit in enumerate(credits)
                for pair in seeding.credit_inputs(f"{prefix}.track.{number}.", credit)], **needs)]


# --- Add a release -------------------------------------------------------------------------------------------------

def _release_draft(context: Mapping[str, object]) -> Json:
    form, album, artist = seeding.RELEASE_FORM, context["album"], context["artist"]
    discogs, facts, group = context["discogs"], context["facts"], context["group"]
    link = _discogs("release", discogs["id"]) if discogs else None
    remote = discogs or {"title": None, "artists": [], "released": None, "release_year": None, "country": None,
                         "barcodes": [], "formats": [], "labels": []}
    fields = []

    def add(key: str, label: str, found, inputs: Callable[[object], Iterable[tuple[str, object]]], **more) -> None:
        if found:
            value, sources, others = found
            fields.append(_field(key, label, more.pop("shown", value), sources, others=others, form=form,
                                 inputs=inputs(value), **more))

    add("title", "Title", _settled([(remote["title"], link), (album["title"], _own(album.get("corrected")))]),
        lambda value: [("name", value)], required=True)
    credit = _discogs_credit(remote["artists"])
    names = _settled([(_credit_text(credit), link), ((artist or {}).get("name"), _own((artist or {}).get("corrected")))],
                     lambda left, right: fold(left) == fold(right) or {fold(left), fold(right)} <= _VARIOUS)
    if names:
        credit = _identified(credit or [{"name": artist["name"]}], artist)
        add("artist", "Artist", names, lambda _value: seeding.credit_inputs("", credit), required=True,
            shown=_credit_text(credit))
    if group:
        add("release_group", "Release group", (group["mbid"], [_musicbrainz("release-group", group["mbid"])], []),
            lambda value: [("release_group", value)], shown=group["title"])
    elif seeding.RELEASE_TYPES.get(str(album["type"])):
        types = seeding.RELEASE_TYPES[album["type"]]
        sources = {"user": [_chosen(album)], "discogs": [link] if discogs else []}.get(album["type_source"])
        if sources:
            add("type", "Album type", (types, sources, []), lambda value: [("type", name) for name in value],
                shown=" + ".join(types))
    descriptions = {str(text).casefold() for item in remote["formats"]
                    for text in item.get("descriptions") or []}
    status = "bootleg" if "unofficial release" in descriptions else "promotion" if "promo" in descriptions else None
    if status:
        add("status", "Status", (status, [link], []), lambda value: [("status", value)], shown=status.capitalize())
    # A tag's year is often another edition's or a guess: a date comes from a page that states it, or stays empty.
    dates = [(remote["released"] or remote["release_year"], link), *_facts(facts, "date")]
    add("date", "Date", _settled(dates, _same_date), lambda value: seeding.date_inputs("events.0.date", value))
    countries = [(country_code(remote["country"]), link),
                 *((country_code(value), source) for value, source in _facts(facts, "country"))]
    country = _settled(countries, lambda left, right: left == right)
    if country:
        add("country", "Country", country, lambda value: [("events.0.country", value)],
            shown=COUNTRY_NAMES.get(country[0], country[0]))
    fields += _label_fields(remote["labels"], facts, link)
    barcodes = [code for code in remote["barcodes"] if seeding.is_barcode(code)]
    if len(barcodes) == 1:
        add("barcode", "Barcode", (barcodes[0], [link], []), lambda value: [("barcode", value)])
    fields += _track_fields(context)
    if discogs:
        add("discogs-link", "Link", (link["url"], [link], []), lambda value: [(f"urls.{seeding.PLACE}.url", value)],
            item="discogs")
    for page in context["pages"]:
        if page["proves_album"]:
            add(f"page-{page['url']}", "Link", (page["url"], [_web(page)], []),
                lambda value: [(f"urls.{seeding.PLACE}.url", value)], item=page["url"])
    notes = ["MusicBrainz shows the filled-in form and checks for duplicates. Nothing is saved until you submit it there."]
    if group:
        notes.append("It is added as another edition of the release MusicBrainz already has.")
    if artist and not artist.get("mbid") and fold(artist["name"]) not in _VARIOUS:
        notes.append(f"MusicBrainz has no artist matched to “{artist['name']}”. Its form lets you find or add the artist"
                     " in this same edit.")
    if not discogs:
        notes.append("Discogs has no matching release, so most values come from the files alone.")
    return {"mode": "form", "form": form, "fields": fields, "notes": notes}


def _fact_key(field: str, value: object) -> str:
    """What two sources' words for one fact share: a label's also without the company words at the end of its name."""
    return label_key(value) or str(value) if field == "label" else fold(value)


def _label_fields(labels, facts, link) -> list[Json]:
    """Each label with its catalogue number. A page's label or number confirms Discogs's, or stands alone."""
    pages = {field: _facts(facts, field) for field in ("label", "catalogue_number")}
    entries = [(None if names_no_label(label["name"]) else label["name"],
                None if str(label.get("catno") or "").casefold() == "none" else label.get("catno"), [link])
               for label in labels]
    # A label given under two of its names is one label; one that stands with two catalogue numbers keeps both.
    numbered = {_fact_key("label", name) for name, catno, _sources in entries if name and catno}
    once: dict[tuple, tuple] = {}
    for name, catno, sources in entries:
        key = _fact_key("label", name) if name else ""
        if catno or name and key not in numbered:
            once.setdefault((key, fold(catno) or catno), (name, catno, sources))
    entries = list(once.values())
    if not entries:
        for field, values in pages.items():
            said: dict[str, tuple[str, list[Json]]] = {}
            for value, source in values:
                said.setdefault(_fact_key(field, value), (str(value), []))[1].append(source)
            for value, sources in said.values():
                entries.append((value, None, sources) if field == "label" else (None, value, sources))
    fields = []
    for place, (name, catno, sources) in enumerate(entries, 1):
        confirming = [source for field, own in (("label", name), ("catalogue_number", catno)) if own
                      for value, source in pages[field]
                      if _fact_key(field, value) == _fact_key(field, own) and source not in sources]
        fields.append(_field(
            f"label-{place}", _FACT_LABELS["label" if name else "catalogue_number"],
            " – ".join(str(part) for part in (name, catno) if part), [*sources, *confirming],
            item=f"label-{place}", form=seeding.RELEASE_FORM,
            inputs=[(f"labels.{seeding.PLACE}.name", name), (f"labels.{seeding.PLACE}.catalog_number", catno)]))
    return fields


# --- Add an artist -------------------------------------------------------------------------------------------------

def _new_artist_draft(context: Mapping[str, object]) -> Json:
    form, artist, discogs = seeding.ARTIST_FORM, context["artist"], context["discogs_artist"]
    link = _discogs("artist", discogs["discogs_artist_id"]) if discogs else None
    name = _settled([(discogs["name"] if discogs else None, link), (artist["name"], TAGS)])
    fields = [_field("name", "Name", name[0], name[1], others=name[2], required=True, form=form,
                     inputs=[("edit-artist.name", name[0])])]
    # Discogs has no such field: a page that lists members is a group's, one with a real name a person's.
    kind = "group" if discogs and discogs["members"] else "person" if discogs and discogs["real_name"] else None
    if kind:
        fields.append(_field("type", "Type", kind.capitalize(), [link], form=form,
                             weak="Discogs gives a real name, which more than a person can have." if kind == "person" else None,
                             inputs=[("edit-artist.type_id", seeding.artist_type_id(kind))]))
    areas = _settled([*([(discogs["country"], link)] if discogs else []),
                      *((country_code(value), source) for value, source in _facts(context["facts"], "country"))],
                     lambda left, right: left == right)
    if areas:
        area = COUNTRY_NAMES.get(areas[0], areas[0])
        # Discogs has no such field either: the country is read out of its profile text.
        fields.append(_field("country", "Area", area, areas[1], others=areas[2], form=form,
                             weak="Only the text of the Discogs profile says this." if [source["kind"] for source in areas[1]] == ["discogs"] else None,
                             inputs=[("edit-artist.area.name", area)]))
    for field, part in (("begin", "begin_date"), ("end", "end_date")):
        dates = _settled(_facts(context["facts"], field), _same_date)
        if dates:
            fields.append(_field(field, _FACT_LABELS[field], dates[0], dates[1], others=dates[2], form=form,
                                 inputs=seeding.date_inputs(f"edit-artist.period.{part}", dates[0])))
    notes = ["MusicBrainz shows the filled-in form and lists artists with a similar name. Nothing is saved until you"
             " submit it there."]
    if discogs:
        fields.append(_field("discogs-link", "Discogs link", link["url"], [link],
                             weak=None if discogs["certain"] else "Only its albums on Discogs point to this artist."))
        # The documented link fields need the link type's number, which no documentation lists: never guessed.
        notes.append("MusicBrainz's form takes a link only with its own type number, which its documentation does"
                     " not list: copy the Discogs link into “External links”.")
    return {"mode": "form", "form": form, "fields": fields, "notes": notes}


# --- Fix an existing entry -----------------------------------------------------------------------------------------

def _page(kind: str, mbid: object, action: str = "") -> Json:
    return {"mode": "copy", "page": seeding.page_url(kind, mbid, action), "fields": [], "notes": [
        "MusicBrainz has no way to fill this page in from outside. It opens as it is, with these values to copy."]}


def _paired_tracks(context: Mapping[str, object]) -> list[tuple[str, str, Json, Json | None, Json | None]]:
    """Each track of the decided release with the file and the Discogs track in its place:
    (key, name, MusicBrainz's, the file's, Discogs's)."""
    release, album, discogs = context["release"], context["album"], context["discogs"]
    entries = [((item["release_disc"], item["release_position"]), (item["disc_number"] or 1, item["track_number"]))
               for item in context["pairing"] or [] if item.get("release_position")]
    # A file holding two tracks, or a track in two files, has no title or length to compare.
    uses = Counter(place for entry in entries for place in zip(("release", "file"), entry))
    pairing = {theirs: ours for theirs, ours in entries if uses["release", theirs] == uses["file", ours] == 1}
    # The stored pairing names the files' own numbers.
    files = {(track["disc"] or 1, track.get("tag_number", track["number"]) if entries else track["number"]): track
             for track in ([] if _holds_songs(context) else album["tracks"])}
    media = [medium for medium in release["media"] or [] if medium.get("tracks")]
    # Discogs is compared only where it lists each disc with as many tracks.
    remote = _discogs_discs(discogs, len(files)) if discogs else []
    remote = remote if [len(disc) for disc in remote] == [len(medium["tracks"]) for medium in media] else []
    paired = []
    for place, medium in enumerate(media):
        disc = medium.get("position") or place + 1
        for number, track in enumerate(medium["tracks"]):
            position = track.get("position") or number + 1
            local = pairing.get((disc, position)) if entries else (
                (1, position) if context["disc_position"] == disc else (disc, position))
            name = f"Track {position}" if len(media) == 1 else f"Disc {disc}, track {position}"
            paired.append((f"track-{disc}-{position}", name, track, files.get(local) if local else None,
                           remote[place][number] if remote else None))
    return paired


def _tracklist_fields(context: Mapping[str, object]) -> list[Json]:
    fields = []
    for key, name, track, file, remote in _paired_tracks(context):
        own = file or {}
        # A title on MusicBrainz is changed only to the files' own, and only where a source outside them states it too.
        if not (own.get("title") and (remote or {}).get("title")) or fold(own["title"]) != fold(remote["title"]):
            continue
        found = _settled([(remote["title"], _discogs_release(context)),
                          (own.get("title"), _own(own.get("title_corrected")))],
                         lambda left, right: str(left) == str(right))
        if found and found[0] != track.get("title"):
            # MusicBrainz has its own rules for capitals and punctuation, so a difference in those alone is no error.
            weak = "It differs only in capitals or punctuation." if fold(found[0]) == fold(track.get("title")) else None
            fields.append(_field(f"{key}-title", name, found[0], found[1], weak=weak, current=track.get("title") or "",
                                 others=found[2]))
    return fields


def _length_fields(context: Mapping[str, object]) -> list[Json]:
    fields = []
    for key, name, track, file, remote in _paired_tracks(context):
        found = _settled([((file or {}).get("length"), MEASURED), ((remote or {}).get("length"), _discogs_release(context))],
                         lambda left, right: abs(int(left) - int(right)) <= _SAME_LENGTH_MS)
        # A missing length is filled in from the files; one MusicBrainz has is changed only where Discogs agrees.
        proven = found and any(source["kind"] == "discogs" for source in found[1])
        if found and (not track.get("length") or proven and abs(int(track["length"]) - int(found[0])) > _SAME_LENGTH_MS):
            fields.append(_field(
                f"{key}-length", f"{name}: {track.get('title') or ''}".rstrip(": "), _length(found[0]), found[1],
                current=_length(track["length"]) if track.get("length") else "",
                others=[{**other, "value": _length(other["value"])} for other in found[2]]))
    return fields


def _discogs_release(context: Mapping[str, object]) -> Json | None:
    return _discogs("release", context["discogs"]["id"]) if context["discogs"] else None


def _once(credit: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
    """The credit with each artist named once, the last one ending it."""
    seen, kept = set(), []
    for artist in credit:
        who = artist.get("artist_mbid") or fold(artist["name"])
        if who not in seen:
            seen.add(who)
            kept.append(artist)
    return [*kept[:-1], {**kept[-1], "join_phrase": ""}] if kept else []


def _credit_fields(context: Mapping[str, object]) -> list[Json]:
    release = context["release"]
    fields = []

    def repeated(key: str, name: str, credit: Sequence[Mapping[str, object]]) -> None:
        once = _once(credit or [])
        if len(once) < len(credit or []):
            fields.append(_field(key, name, _credit_text(once), [_musicbrainz("release", release["mbid"])],
                                 current=_credit_text(credit)))

    repeated("release-credit", "Release artist", release["artist_credit"])
    for key, name, track, _file, _remote in _paired_tracks(context):
        repeated(f"{key}-credit", name, track.get("artist_credit"))
    return fields


def _detail_fields(context: Mapping[str, object]) -> list[Json]:
    """What the release leaves empty that its Discogs release states: ``detail_values`` is the database's answer
    (0657's ``release_detail_values``), the same one that lists the row."""
    release, discogs, found = context["release"], context["discogs"], context.get("detail_values") or {}
    if not discogs:
        return []
    link = _discogs("release", discogs["id"])
    same = context["discogs_link"] == "url_relation" or bool(
        release["barcode"] and re.sub(r"\D", "", release["barcode"]) in (discogs["barcodes"] or []))
    weak = None if same else "Discogs's edition fits the files, but nothing says it is this MusicBrainz release."
    code = found.get("country")
    values = (
        ("barcode", "Barcode", found.get("barcode")), ("date", "Date", found.get("date")),
        ("country", "Country", COUNTRY_NAMES.get(code, code) if code else None),
        ("discogs-link", "Discogs link", link["url"] if context["discogs_link"] == "tracks" else None))
    return [_field(key, label, value, [link], weak=weak, current="") for key, label, value in values if value]


def _fact_fields(facts: Iterable[Mapping[str, object]], fields: Iterable[str]) -> list[Json]:
    """The web facts MusicBrainz lacks, the same one of several pages once."""
    grouped: dict[tuple, list[Mapping[str, object]]] = {}
    for fact in facts:
        if fact["field"] in fields:
            place = (fact.get("disc_number"), fact.get("track_number"))
            said = _fact_key(fact["field"], fact["value"])
            grouped.setdefault((fact["field"], place, said, fold(fact.get("role"))), []).append(fact)
    shown = []
    for (field, (disc, track), _value, _role), same in grouped.items():
        value = _length(same[0]["value"]) if field == "length" else same[0]["value"]
        where = f" (disc {disc}, track {track})" if track else ""
        role = f" – {same[0]['role']}" if same[0].get("role") else ""
        shown.append(_field(f"fact-{same[0]['id']}", f"{_FACT_LABELS[field]}{where}", f"{value}{role}",
                            [_web(fact) for fact in same]))
    return shown


_NO_PROOF = "Nothing outside the files confirms their titles, so no change is proposed."


def _unnamed_release_page(context: Mapping[str, object]) -> Json:
    """A release found with a heading among its tracks is not taken for the album's, so only its artist is known."""
    artist = context["artist"] or {}
    draft = _page("artist", artist.get("mbid"))
    if not artist.get("mbid"):
        draft["page"] = f"{seeding.MUSICBRAINZ}/"
    # The tracks are named only as a source outside the files lists them.
    draft["fields"] = [{**field, "inputs": [], "item": None} for field in _track_fields(context)
                       if field["key"].endswith("-titles") and not field["others"]
                       and any(source["kind"] not in {"tags", "corrected"} for source in field["sources"])]
    draft["notes"].append("MusicBrainz lists a heading as a track of this album. Open its release there and compare the tracks.")
    if not draft["fields"]:
        draft["notes"].append(_NO_PROOF)
    return draft


def _album_page(context: Mapping[str, object], kind: str) -> Json:
    group, release = context["group"], context["release"]
    if kind == "release_type":
        form = seeding.release_group_form(group["mbid"])
        draft = {"mode": "form", "form": form, "fields": [], "notes": [
            "MusicBrainz opens the album with this type chosen. Check it there; nothing else of the album changes."]}
        album, types = context["album"], seeding.RELEASE_TYPES.get(str(context["album"]["type"]))
        now = [group["primary_type"], *(group.get("secondary_types") or [])] if group.get("primary_type") else []
        # A type MusicBrainz already has gives way only to one chosen here, never to one the app derived.
        source = _chosen(album) if album["type_source"] == "user" else None if now else _discogs_release(context)
        known = types and source and album["type_source"] in {"user", "discogs"}
        if known and not seeding.has_release_types(now, types):
            draft["fields"] = [_field("type", "Album type", " + ".join(types), [source], current=" + ".join(now),
                                      form=form, inputs=seeding.type_inputs(types))]
        else:
            draft["notes"].append("Nothing here says what type it is.")
        return draft
    draft = _page("release", release["mbid"], "edit") if release else _page("release-group", group["mbid"], "edit")
    facts = [*(_FACT_LABELS.keys() - {"begin", "end", "member"})]
    if kind == "release_facts":
        draft["fields"] = _fact_fields(context["facts"], facts)
        if any(fact["field"] == "person" for fact in context["facts"]):
            draft["notes"].append("Credits of people go on the page's “Edit relationships” tab.")
        return draft
    draft["fields"] = {"tracklist": _tracklist_fields, "track_lengths": _length_fields, "credits": _credit_fields,
                       "release_details": _detail_fields}[kind](context)
    if kind == "track_lengths":
        draft["notes"].append("MusicBrainz sets a disc's lengths from its disc ID when it has one; they cannot be typed then.")
        if not draft["fields"]:
            draft["notes"].append(
                "The files hold several songs each, so nothing here says how long one song is." if _holds_songs(context)
                else "The tracks without a length are not among the files here, so nothing here says how long they are.")
    if kind == "release_details" and not draft["fields"]:
        # The list goes by what Discogs has; "UK & Europe", or two barcodes, is nothing MusicBrainz can be told.
        draft["notes"].append("Discogs names no single country or barcode here, so there is nothing to copy.")
    if kind == "tracklist" and not draft["fields"]:
        draft["notes"].append(_NO_PROOF)
    return draft


def _names_of(known: Mapping[str, object]) -> set[str]:
    return {fold(name) for name in (known["canonical_name"], known["preferred_native_name"], *known["aliases"]) if name}


def _alias_fields(context: Mapping[str, object]) -> list[Json]:
    artist, discogs = context["artist"], context["discogs_artist"]
    if not discogs:
        return []
    link, known = _discogs("artist", discogs["discogs_artist_id"]), _names_of(context["known_artist"])
    said: dict[str, tuple[str, list[Json]]] = {}
    for name, source in ((artist["name"], TAGS), (discogs["name"], link),
                         *((name, link) for name in discogs["name_variations"])):
        if fold(name) not in known:
            text, sources = said.setdefault(fold(name), (name, []))
            if source not in sources:
                sources.append(source)
    main = {fold(artist["name"]), fold(discogs["name"])}
    return [_field(f"alias-{key}", "Alias", name, sources,
                   weak=None if key in main else "A name variation on Discogs; it may be one release's misprint.")
            for key, (name, sources) in list(said.items())[:_MOST_NAMES]]


def _artist_page(context: Mapping[str, object], kind: str) -> Json:
    mbid, discogs = context["artist"]["mbid"], context["discogs_artist"]
    draft = _page("artist", mbid, "add-alias" if kind == "aliases" else "edit")
    link = _discogs("artist", discogs["discogs_artist_id"]) if discogs else None
    if kind == "artist_link" and discogs and context["known_artist"]["discogs_artist_id"] is None:
        draft["fields"].append(_field(
            "discogs-link", "Discogs link", link["url"], [link], current="",
            weak=None if discogs["certain"] else "Only its albums on Discogs point to this artist."))
        draft["notes"].append("MusicBrainz may already list several Discogs pages for this artist. Check its links first.")
    if kind == "aliases":
        draft["fields"] = _alias_fields(context)
    if kind == "memberships":
        members = _fact_fields(context["facts"], ("member",))
        # Discogs numbers same-named artists ("Name (2)"): the number is no part of the name a page gives.
        listed = {fold(artist_name(item["name"])) for item in (discogs or {}).get("members") or []}
        for field in members:
            if fold(str(field["value"]).split(" – ")[0]) in listed:
                field.update(sources=[*field["sources"], link], weak=None, on=True)
        named = {fold(str(field["value"]).split(" – ")[0]) for field in members}
        # What Discogs alone lists is a suggestion: its lists also hold guests, and names differ between the two.
        members += [_field(f"member-{fold(name)}", _FACT_LABELS["member"], name, [link],
                           weak="Only Discogs lists this member. MusicBrainz may know them under another name.")
                    for name in dict.fromkeys(context.get("discogs_members") or []) if fold(name) not in named]
        draft["fields"] = members
        draft["notes"] += ["Members are relationships: use “Add relationship” on the artist's page."] if members else []
    if kind == "artist_facts":
        draft["fields"] = _fact_fields(context["facts"], ("begin", "end", "country"))
    return draft


# --- Recordings ----------------------------------------------------------------------------------------------------

def _work_draft(context: Mapping[str, object]) -> Json:
    recording, inferred = context["recording"], context["inferred_work"]
    draft = _page("recording", recording["mbid"], "edit")
    if inferred:
        sure = "length_agrees" in inferred["basis"] or int(inferred["evidence_count"]) > 1
        draft["fields"] = [_field(
            "work", "Work", inferred["work_title"], [_musicbrainz("recording", inferred["evidence_recording_mbid"])],
            current="", weak=None if sure else "Only one other recording of this title, of another length, names it."),
            _field("work-link", "Work link", seeding.page_url("work", inferred["work_mbid"]),
                   [_musicbrainz("recording", inferred["evidence_recording_mbid"])], needs="work")]
        draft["notes"].append("Add it as a “recording of” relationship. The source is another recording of this title by"
                              " the same artist, which MusicBrainz links to the work.")
    return draft


def _duplicate_draft(context: Mapping[str, object]) -> Json:
    recording, twin = context["recording"], context["twin"]
    draft = _page("recording", recording["mbid"])
    draft["notes"] = ["These may be one recording entered twice: same title, artist and length, on different releases."
                      " Listen or compare before merging: a new take can look the same.",
                      "On each page choose “Merge”, then submit the merge there."]
    for key, item in (("first", recording), ("second", twin)):
        if item:
            draft["fields"].append(_field(
                key, "First recording" if key == "first" else "Second recording",
                seeding.page_url("recording", item["mbid"]), [_musicbrainz("recording", item["mbid"])],
                weak="Only the title, artist and length agree.",
                others=[{"value": f"{item['title']} ({_length(item['length_ms'])})", "source": "MusicBrainz"}]))
    return draft


# --- Discogs -------------------------------------------------------------------------------------------------------

def _discogs_draft(context: Mapping[str, object]) -> Json:
    """Discogs gaps are only listed: a link, and nothing prepared. An album Discogs has in other editions opens the
    closest one its edition check saw."""
    release, artist, closest = context["discogs"], context["discogs_artist"], context.get("discogs_closest")
    draft = {"mode": "link", "page": "https://www.discogs.com/", "fields": [], "notes": []}
    if release or artist:
        draft["page"] = (_discogs("release", release["id"]) if release
                         else _discogs("artist", artist["discogs_artist_id"]))["url"]
    elif str(closest or "").isdigit():
        draft["page"] = _discogs("release", closest)["url"]
        draft["notes"] = ["Discogs has this album, but no edition that fits the files. Its closest edition opens."]
    return draft


def _series_draft(context: Mapping[str, object]) -> Json:
    """The albums a series lacks, as many on as its page takes at a time. ``missing_albums`` are the rows of
    ``library.musicbrainz_series_missing_albums``; the pages that list an album are its evidence."""
    form = seeding.series_form(context["series_mbid"])
    fields, on = [], 0
    for album in context["missing_albums"]:
        number = album["list_number"]
        field = _field(f"album:{album['release_group_mbid']}", str(album["title"]),
                       " \N{BULLET} ".join(filter(None, (album["artist"], number and f"Number {number}"))) or album["title"],
                       [_web({"site": source["name"], "url": source["url"]}) for source in album["sources"]],
                       form=form, inputs=seeding.series_inputs(album["release_group_mbid"], number),
                       item=album["release_group_mbid"])
        on += field["on"]
        fields.append({**field, "on": field["on"] and on <= form["most"]})
    return {"mode": "form", "form": form, "fields": fields, "notes": [
        "MusicBrainz opens the series with these albums added. Check them there; nothing else in the series changes.",
        *([f"MusicBrainz takes {form['most']} albums at a time. Leave on {form['most']} at most, and come back for the rest."]
          if len(fields) > form["most"] else [])]}


def _relationship_draft(pair: Mapping[str, object]) -> Json:
    """The member a band lacks on MusicBrainz, on the band's own page. ``pair`` is a row of
    ``library.missing_artist_relationships``: Discogs states the membership on one page or on both."""
    form, former = seeding.membership_form(pair["band_mbid"]), pair["active"] is False
    sources = [{**_discogs("artist", pair[f"{side}_discogs_id"]), "name": f"{pair[f'{side}_name']} on Discogs"}
               for side in ("band", "member")]
    return {"mode": "form", "form": form, "fields": [
        _field("member", "Former member" if former else "Member", pair["member_name"], sources, required=True, form=form,
               inputs=seeding.membership_inputs(pair["member_mbid"], former=former))], "notes": [
        "MusicBrainz opens the band with this member added. Check it there; nothing else of the band changes."]}


def build_draft(kind: str, context: Mapping[str, object]) -> Json:
    """The draft of one contribution (this module's docstring). ``context`` is
    ``musicbrainz_contributions_postgres.load_context``'s."""
    if kind in DISCOGS_KINDS:
        return _discogs_draft(context)
    if kind == "series_albums":
        return _series_draft(context)
    if kind == RELATIONSHIP_KIND:
        return _relationship_draft(context)
    # A page that copies Discogs names no label either.
    context = {**context, "facts": [fact for fact in context.get("facts") or []
                                    if fact["field"] != "label" or not names_no_label(fact["value"])]}
    if kind in {"add_release", "add_edition"}:
        return _release_draft(context)
    if kind == "recording_work":
        return _work_draft(context)
    if kind == "duplicate_recordings":
        return _duplicate_draft(context)
    if kind == "tracklist" and not context["release"]:
        return _unnamed_release_page(context)
    if context.get("album"):
        return _album_page(context, kind)
    return _new_artist_draft(context) if kind == "add_artist" else _artist_page(context, kind)
