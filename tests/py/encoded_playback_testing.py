"""Reads a playback stream the way a client does. Owner decision (2026-12-08): raw audio is never
sent, so a test that checks decoded samples decodes the stream's FLAC and keeps what it declares."""

from __future__ import annotations

from array import array
import asyncio
import subprocess
from typing import Awaitable

from music_app.services.ffmpeg_runtime import resolve_ffmpeg_executable
from music_app.services.playback_encoded import EncodedStream


def read_stream(opening: Awaitable[EncodedStream]) -> tuple[EncodedStream, bytes]:
    """The stream `opening` opens, and every byte of it, read to its end in one event loop."""
    async def scenario() -> tuple[EncodedStream, bytes]:
        stream = await opening
        stream.grant_credit(1 << 40)
        payload = bytearray()
        while chunk := (await stream.read_credited_frames(max_frames=1 << 20)).pcm:
            payload += chunk
        await stream.finish()
        return stream, bytes(payload)

    return asyncio.run(scenario())


def client_samples(opening: Awaitable[EncodedStream], *, executable: str | None = None) -> tuple[EncodedStream, array]:
    """The stream `opening` opens, and the interleaved stereo samples a client keeps of its FLAC."""
    stream, payload = read_stream(opening)
    assert stream.codec == "flac", stream.codec
    pcm = subprocess.run(
        [executable or resolve_ffmpeg_executable(), "-v", "error", "-f", "flac", "-i", "pipe:0",
         "-f", "f32le", "-c:a", "pcm_f32le", "-ac", "2", "pipe:1"],
        input=payload, capture_output=True, check=True, timeout=60,
    ).stdout
    samples = array("f")
    samples.frombytes(pcm)
    return stream, samples[2 * stream.skip_frames: 2 * (stream.skip_frames + stream.total_frames)]
