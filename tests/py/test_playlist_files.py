from __future__ import annotations

import asyncio
import json
import struct
from itertools import zip_longest
import threading

import pytest

from music_app.routes import saved_lists_asgi
from music_app.services.playlist_files import (
    SUPPORTED_EXTENSIONS, PlaylistEntry, PlaylistFileError, read_playlist,
)

_FPL_SIGNATURE = bytes.fromhex("e1a09c91f83c7742852c3bcc1401d3f2")


def fpl(*entries: tuple, lengths: tuple[float, ...] = ()) -> bytes:
    """A foobar2000 playlist as foobar2000 writes it: (address, tags with their values or None, subsong), and for a cue
    sheet's song the audio file it names. `lengths`: the songs' seconds."""
    texts, offsets = bytearray(), {}

    def at(value: str) -> int:
        if value not in offsets:
            offsets[value] = len(texts)
            texts.extend(value.encode() + b"\0")
        return offsets[value]

    records = b""
    for (address, tags, subsong, *audio), seconds in zip_longest(entries, lengths, fillvalue=0.0):
        records += struct.pack("<III", 0 if tags is None else 1, at(address), subsong)
        if tags is None:
            continue
        pairs, values = [], []
        for name, held in tags:
            pairs += [len(values), at(name)]
            values += [at(value) for value in held]
        technical = [at("codec"), at("MP3"), *(at(text) for name in audio for text in ("referenced_file", name))]
        words = [len(tags), len(technical) // 2, len(values), *pairs, len(values), *values, *technical]
        records += struct.pack("<qqdffffI", 1, 2, seconds, 0, 0, 0, 0, len(words)) + struct.pack(f"<{len(words)}I", *words)
    return _FPL_SIGNATURE + struct.pack("<I", len(texts)) + bytes(texts) + struct.pack("<I", len(entries)) + records


def test_a_foobar_playlist_gives_each_songs_path_and_names_in_order():
    data = fpl(
        ("file://D:\\Music\\Анна\\100% live.mp3", [
            ("ALBUM", ["Город"]), ("ARTIST", ["Анна", "Second"]), ("GENRE", ["Rock"]), ("TITLE", ["Дом"]),
            ("TRACKNUMBER", ["07/12"])], 0),
        ("file://D:\\Music\\live.cue", None, 3),
        ("file://D:\\Music\\CDImage.ape.cue", [("TITLE", ["Low"])], 2, "CDImage.ape"),
        lengths=(61.5,))
    assert read_playlist("My list.FPL", data) == [
        PlaylistEntry("D:\\Music\\Анна\\100% live.mp3", artist="Анна", album="Город", title="Дом", number=7, seconds=61.5),
        PlaylistEntry("D:\\Music\\live.cue", subsong=3),
        PlaylistEntry("D:\\Music\\CDImage.ape.cue", title="Low", subsong=2, audio="CDImage.ape"),
    ]


def test_a_live_foobar_playlist_keeps_its_plain_paths():
    data = "\ufefffile://D:\\Music\\a #1.mp3\r\nfile://D:\\Music\\b%20c.mp3\r\n".encode()
    assert [entry.path for entry in read_playlist("x.fplite", data)] == ["D:\\Music\\a #1.mp3", "D:\\Music\\b%20c.mp3"]


@pytest.mark.parametrize(("name", "text"), [
    ("a.m3u8", "#EXTM3U\n#EXTALB:Album\n#EXTINF:10,Artist - Song\nD:\\M\\1.mp3\n\nfile:///D:/M/My%20song.mp3\n"),
    ("a.pls", "[playlist]\nFile2=file:///D:/M/My%20song.mp3\nFile1=D:\\M\\1.mp3\nTitle1=Artist - Song\nNumberOfEntries=2\n"),
    ("a.xspf", '<?xml version="1.0"?><playlist xmlns="http://xspf.org/ns/0/"><trackList><track><location>D:\\M\\1.mp3'
               "</location><creator>Artist</creator><album>Album</album><title>Song</title></track><track><location>"
               "file:///D:/M/My%20song.mp3</location></track></trackList></playlist>"),
    ("a.wpl", '<?wpl version="1.0"?><smil><body><seq><media src="D:\\M\\1.mp3"/><media src="D:/M/My song.mp3"/>'
              "</seq></body></smil>"),
    ("a.zpl", '<?zpl version="2.0"?><smil><body><seq><media src="D:\\M\\1.mp3" trackArtist="Artist" '
              'trackTitle="Song" albumTitle="Album"/><media src="D:/M/My song.mp3"/></seq></body></smil>'),
    ("a.asx", '<ASX version="3"><Entry><Title>Song</Title><Author>Artist</Author><Ref HREF="D:\\M\\1.mp3"/></Entry>'
              '<entry><ref href = "D:/M/My song.mp3"></entry></asx>'),
])
def test_every_format_gives_the_same_songs(name, text):
    first, second = read_playlist(name, text.encode())
    assert (first.path, second.path) == ("D:\\M\\1.mp3", "D:/M/My song.mp3")
    if name != "a.wpl":
        assert (first.artist, first.title) == ("Artist", "Song")


@pytest.mark.parametrize(("encoding", "folder"), [("cp1251", "Кино"), ("cp1252", "Motörhead"), ("utf-16", "Кино")])
def test_an_old_m3u_is_read_in_the_code_page_it_was_written_in(encoding, folder):
    assert read_playlist("a.m3u", f"{folder}\\1.mp3".encode(encoding))[0].path == f"{folder}\\1.mp3"


@pytest.mark.parametrize(("name", "data"), [
    ("a.fpl", b"not a playlist"),
    ("a.fpl", fpl(("file://D:\\a.mp3", [("TITLE", ["A"])], 0))[:-9]),
    ("a.xspf", b"<playlist>"),
    ("a.xspf", b'<!DOCTYPE x [<!ENTITY a "aaaa">]><playlist>&a;</playlist>'),
    ("a.mp3", b""),
])
def test_a_file_that_is_no_playlist_says_so(name, data):
    with pytest.raises(PlaylistFileError):
        read_playlist(name, data)


def test_the_supported_types():
    assert SUPPORTED_EXTENSIONS == (
        ".fpl", ".fplite", ".m3u", ".m3u8", ".pls", ".xspf", ".wpl", ".zpl", ".asx")


def _lines(run):
    async def read():
        return [json.loads(line) async for line in saved_lists_asgi._progress_lines(run)]
    return asyncio.run(read())


def test_a_file_being_read_says_how_far_it_is_and_then_its_answer():
    def run(progress):
        for done in (0.15, 0.151, 0.5):  # the same percent is said once
            progress(done)
        return {"preview": 1}
    assert _lines(run) == [{"progress": 15}, {"progress": 50}, {"ok": True, "preview": 1}]


def test_a_file_that_cannot_be_read_says_why_and_a_fault_says_nothing_private():
    def damaged(_progress):
        raise PlaylistFileError("This playlist is empty.")

    def fault(_progress):
        raise RuntimeError("secret")
    assert _lines(damaged) == [{"ok": False, "error": "This playlist is empty."}]
    assert _lines(fault) == [{"ok": False, "error": "This file could not be read. Please try again."}]


def test_reading_ends_when_its_reader_leaves():
    left, ended = threading.Event(), threading.Event()

    def run(progress):
        progress(0.1)
        left.wait(5)
        try:
            progress(0.2)
        except BaseException:
            ended.set()
            raise
        return {}

    async def leave():
        lines = saved_lists_asgi._progress_lines(run)
        await anext(lines)
        await lines.aclose()
        left.set()
    asyncio.run(leave())
    assert ended.wait(5)  # the work ends on its own thread
