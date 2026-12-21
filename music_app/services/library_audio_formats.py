"""The audio files the library indexes, named by their extension (config `SUPPORTED_EXTENSIONS`).

Owner decision (2026-12-11): WavPack (.wv) and TTA (.tta) albums enter the library; both already
stream as their own audio (`playback_own_lossless`). Monkey's Audio (.ape) joins them, tagged with APEv2
the same way; it streams as FLAC of its audio (`playback_encoded`)."""

LIBRARY_AUDIO_EXTENSIONS = (".mp3", ".flac", ".m4a", ".aac", ".ogg", ".wav", ".wv", ".tta", ".ape")
