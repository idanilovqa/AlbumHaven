"""A digest of a file's audio data without its tags and covers, so that copies of one file are known as one recording
though their tags differ. Another encoding of the recording has another digest: that takes a fingerprint."""
from __future__ import annotations

import hashlib
import os
from typing import BinaryIO

_CHUNK = 1 << 20


def audio_digest(path: str) -> bytes:
    """The digest of an MP3 or FLAC file; empty for another kind, or one without audio data."""
    with open(path, "rb") as file:
        start = _after_id3(file)
        file.seek(start)
        head = file.read(42)
        if head[:4] == b"fLaC":
            # The encoder's own MD5 of the decoded sound, in the stream information that always comes first.
            signature = head[26:42]
            return hashlib.sha256(b"flac" + signature).digest() if len(signature) == 16 and any(signature) else b""
        if os.path.splitext(path)[1].lower() != ".mp3":
            return b""
        end = _before_tags(file)
        digest, left, begun = hashlib.sha256(b"mp3"), end - start, False
        file.seek(start)
        while left > 0 and (chunk := file.read(min(_CHUNK, left))):
            left -= len(chunk)
            if not begun:
                # Padding a tag left behind in front of the first frame.
                chunk = chunk.lstrip(b"\0")
                begun = bool(chunk)
            digest.update(chunk)
        return digest.digest() if begun else b""


def _after_id3(file: BinaryIO) -> int:
    """Where the ID3v2 tags at the front end."""
    start = 0
    while True:
        file.seek(start)
        head = file.read(10)
        if len(head) < 10 or head[:3] != b"ID3":
            return start
        size = 0
        for byte in head[6:10]:
            size = size << 7 | byte & 0x7F
        start += 10 + size + (10 if head[5] & 0x10 else 0)


def _before_tags(file: BinaryIO) -> int:
    """Where the audio data ends: before an APEv2 and an ID3v1 tag."""
    end = file.seek(0, os.SEEK_END)
    if end >= 128:
        file.seek(end - 128)
        if file.read(3) == b"TAG":
            end -= 128
    if end >= 32:
        file.seek(end - 32)
        footer = file.read(32)
        if footer[:8] == b"APETAGEX":
            has_header = footer[23] & 0x80
            end -= int.from_bytes(footer[12:16], "little") + (32 if has_header else 0)
    return max(0, end)
