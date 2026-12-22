"""The audio files the library indexes, named by their extension (config `SUPPORTED_EXTENSIONS`).

Owner decision (2026-12-11): WavPack (.wv) and TTA (.tta) albums enter the library; both already
stream as their own audio (`playback_own_lossless`). Monkey's Audio (.ape) joins them, tagged with APEv2
the same way; it streams as FLAC of its audio (`playback_encoded`). Opus (.opus, Vorbis comments) streams as
its own audio; DSD Stream Files (.dsf, an ID3v2 chunk, `dsf_tag_file`) stream as FLAC of FFmpeg's decode. An
Alcohol 120% CD image (.mdf, described by its .mds) is one image whose audio tracks are its CUE tracks (`cd_image`)."""

LIBRARY_AUDIO_EXTENSIONS = (
    ".mp3", ".flac", ".m4a", ".aac", ".ogg", ".opus", ".wav", ".wv", ".tta", ".ape", ".dsf", ".mdf",
)
