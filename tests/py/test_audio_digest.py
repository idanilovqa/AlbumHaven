"""The digest of a file's audio data: copies of one file agree whatever their tags, other sound does not."""
import pytest

from music_app.services.audio_digest import audio_digest

SOUND = b"\xff\xfb\x90\x64" + bytes(range(256)) * 6000


def _id3(size: int, footer: bool = False) -> bytes:
    length = bytes(size >> shift & 0x7F for shift in (21, 14, 7, 0))
    return b"ID3\x04\x00" + (b"\x10" if footer else b"\x00") + length + b"t" * size + (b"3DI" + b"\0" * 7 if footer else b"")


def _ape(size: int, header: bool) -> bytes:
    def edge(flag: int) -> bytes:
        return b"APETAGEX" + (2000).to_bytes(4, "little") + (size + 32).to_bytes(4, "little") + b"\0\0\0\0" + bytes(
            [0, 0, 0, flag]) + b"\0" * 8
    return (edge(0xA0) if header else b"") + b"a" * size + edge(0x80 if header else 0)


def _digest(tmp_path, content: bytes, name: str = "song.mp3") -> bytes:
    path = tmp_path / name
    path.write_bytes(content)
    return audio_digest(str(path))


@pytest.mark.parametrize("copy", [
    _id3(5000) + SOUND, _id3(300, footer=True) + SOUND, _id3(10) + _id3(20) + SOUND, _id3(64) + b"\0" * 900 + SOUND,
    SOUND + b"TAG" + b"n" * 125, SOUND + _ape(400, header=True), SOUND + _ape(400, header=False) + b"TAG" + b"n" * 125,
], ids=["id3v2", "footer", "two tags", "padding", "id3v1", "ape", "ape and id3v1"])
def test_copies_of_one_mp3_agree_whatever_tags_they_carry(tmp_path, copy):
    assert _digest(tmp_path, copy) == _digest(tmp_path, SOUND) != b""


def test_one_changed_byte_of_sound_is_another_digest(tmp_path):
    assert _digest(tmp_path, SOUND) != _digest(tmp_path, SOUND[:-1] + b"\x01")


def test_a_flac_file_is_known_by_the_sound_its_header_signs(tmp_path):
    def flac(signature: bytes, rest: bytes) -> bytes:
        return b"fLaC\x00\x00\x00\x22" + b"s" * 18 + signature + rest
    first = _digest(tmp_path, flac(b"m" * 16, b"cover one"), "song.flac")
    assert first == _digest(tmp_path, _id3(40) + flac(b"m" * 16, b"cover two"), "song.flac") != b""
    assert first != _digest(tmp_path, flac(b"n" * 16, b"cover one"), "song.flac")
    # An encoder that left the signature out says nothing.
    assert _digest(tmp_path, flac(b"\0" * 16, b""), "song.flac") == b""


def test_files_without_a_digest(tmp_path):
    assert _digest(tmp_path, SOUND, "song.m4a") == b""
    assert _digest(tmp_path, b"") == _digest(tmp_path, _id3(500)) == b""
