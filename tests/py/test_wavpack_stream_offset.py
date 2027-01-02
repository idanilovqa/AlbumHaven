"""Where FFmpeg and the length readers find a WavPack file's stream (playback_own_lossless owns the search).

A WavPack file whose first bytes are a block header is read exactly as before: its path, one 4-byte read, never the
bounded block search. A disc image wrapping the stream (an ".iso.wv" rip) is read from its first block."""
from __future__ import annotations

from pathlib import Path

import pytest

from tests.py.lossless_formats_testing import ISO_WAVPACK_OFFSET, wrap_in_iso_image, write_tagged_track


@pytest.fixture
def stream(tmp_path) -> Path:
    return write_tagged_track(tmp_path / "stream.wv", seconds=3, tags={})


def test_a_plain_wavpack_file_takes_todays_input_without_the_block_search(stream, monkeypatch):
    from music_app.services import playback_own_lossless

    searched = []
    real_probe = playback_own_lossless._probe_wavpack
    monkeypatch.setattr(playback_own_lossless, "_probe_wavpack",
                        lambda *args: searched.append(args) or real_probe(*args))

    assert playback_own_lossless.ffmpeg_input(stream) == str(stream)
    assert playback_own_lossless.ffmpeg_input(stream.with_name("absent.flac")) == str(stream.with_name("absent.flac"))
    assert searched == []


def test_a_wavpack_stream_wrapped_in_a_disc_image_is_read_from_its_first_block(stream, tmp_path):
    from music_app.services.playback_own_lossless import ffmpeg_input, wavpack_length_seconds
    from music_app.services.playback_pcm import read_native_audio

    image = wrap_in_iso_image(stream, tmp_path / "Concert.iso.wv")

    assert ffmpeg_input(image) == f"subfile,,start,{ISO_WAVPACK_OFFSET},end,0,,:{image}"
    assert wavpack_length_seconds(image) == pytest.approx(3.0)
    assert read_native_audio(image) == ("wavpack", 44100, pytest.approx(3.0))


def test_a_waveform_of_a_wavpack_stream_in_a_disc_image_matches_the_plain_streams(stream, tmp_path):
    import asyncio

    from music_app.services.waveform_peaks import build_waveform_peaks

    image = wrap_in_iso_image(stream, tmp_path / "Concert.iso.wv")

    def peaks(path):
        return asyncio.run(build_waveform_peaks(path, bins=32, cancel_event=asyncio.Event()))

    assert peaks(image) == peaks(stream)


def test_a_loop_cut_from_a_wavpack_stream_in_a_disc_image_is_written(stream, tmp_path):
    from music_app.services.loops import create_loop_file

    image = wrap_in_iso_image(stream, tmp_path / "Concert.iso.wv")
    config = {"DATA_DIR": str(tmp_path / "data")}

    assert create_loop_file(config, image, 0.5, 1.5, loop_id="wrapped").stat().st_size > 0
