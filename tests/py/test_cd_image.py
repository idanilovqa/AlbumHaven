"""Alcohol 120% audio-CD images (.mdf + .mds) are one album of virtual tracks: the image's CUE tracks.

Every image is synthetic (lossless_formats_testing.write_cd_image): a tiny table of contents and a few sectors of
tone per audio track. No media.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from config import Config
from music_app.services import cd_image, metadata
from music_app.services.library_indexing import discover_cue_sources
from tests.py.lossless_formats_testing import ImageTrack, mds_bytes, write_cd_image, write_tagged_track

# Three audio tracks of 2, 1 and 3 seconds (75 sectors a second).
_TRACKS = [ImageTrack(150), ImageTrack(75), ImageTrack(225)]


def _album(root: Path, tracks=_TRACKS, **options) -> Path:
    return write_cd_image(root / "Saltwind" / "Amberline", "Amberline", tracks, **options)


def _programs(image: Path, root: Path):
    entry = metadata.read_metadata_for_file(image)
    return entry, discover_cue_sources(root, [image], metadata_by_path={str(image): entry},
                                       supported_extensions=set(Config.SUPPORTED_EXTENSIONS))


def test_the_library_indexes_cd_images_by_their_mdf():
    assert ".mdf" in Config.SUPPORTED_EXTENSIONS
    assert ".mds" not in Config.SUPPORTED_EXTENSIONS


def test_an_mds_table_of_contents_gives_each_tracks_mode_start_and_length():
    image = cd_image.parse_mds(mds_bytes([ImageTrack(100, audio=False), *_TRACKS]))

    assert [(track.number, track.audio, track.start_sector, track.sectors) for track in image.tracks] == [
        (1, False, 0, 100), (2, True, 100, 150), (3, True, 250, 75), (4, True, 325, 225)]
    assert image.audio_sectors == 450
    assert image.audio_bytes == (100 * 2352, 550 * 2352)


def test_the_musicbrainz_disc_id_is_the_documented_one_for_the_documented_table_of_contents():
    # https://musicbrainz.org/doc/Disc_ID_Calculation: 6 tracks at 150, 15363, 32314, 46592, 63414, 80489 and a
    # lead-out at 95462 (sectors with the 150-sector lead-in).
    starts = [150, 15363, 32314, 46592, 63414, 80489, 95462]
    tracks = [ImageTrack(end - start) for start, end in zip(starts, starts[1:])]

    assert cd_image.musicbrainz_disc_id(cd_image.parse_mds(mds_bytes(tracks))) == "49HHV7Eb8UKF3aQiNmu1GR8vKTY-"


def test_an_enhanced_cds_data_session_is_left_out_of_its_disc_id_as_libdiscid_reads_the_disc():
    starts = [150, 15363, 32314, 46592, 63414, 80489, 95462]
    audio = [ImageTrack(end - start) for start, end in zip(starts, starts[1:])]
    # Its data session starts where the audio's lead-out and the next lead-in end.
    enhanced = cd_image.parse_mds(mds_bytes([*audio[:-1], ImageTrack(audio[-1].sectors + 11_400),
                                             ImageTrack(5000, audio=False, session=2)]))

    assert cd_image.musicbrainz_disc_id(enhanced) == "49HHV7Eb8UKF3aQiNmu1GR8vKTY-"


def test_a_cd_image_reads_its_folders_names_its_length_cd_audio_and_disc_id(tmp_path):
    image = _album(tmp_path)

    entry = metadata.read_metadata_for_file(image)

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "duration_seconds", "codec",
                                        "sample_rate", "bit_depth", "bitrate")} == {
        "album": "Amberline", "album_artist": "Saltwind", "artist": "Saltwind", "duration_seconds": 6,
        "codec": "CD-DA", "sample_rate": 44_100, "bit_depth": 16, "bitrate": 1_411_200,
    }
    assert entry["musicbrainz_disc_id"] == cd_image.musicbrainz_disc_id(cd_image.read_cd_image(image))
    assert "cd_image_problem" not in entry


def test_a_cd_images_audio_tracks_are_one_cue_program_of_the_image_titled_track_nn(tmp_path):
    image = _album(tmp_path)

    _entry, [candidate] = _programs(image, tmp_path)

    assert (candidate.source_kind, candidate.media_paths, candidate.program.problems) == (
        "embedded", (image.resolve(),), ())
    assert [(track.number, track.title, track.start_frame, track.end_frame) for track in candidate.program.tracks] == [
        (1, "Track 01", 0, 150), (2, "Track 02", 150, 225), (3, "Track 03", 225, 450)]
    assert (candidate.program.album_title, candidate.program.performer) == ("Amberline", "Saltwind")


def test_a_mixed_mode_cds_data_track_is_never_a_track(tmp_path):
    image = _album(tmp_path, [ImageTrack(300, audio=False), *_TRACKS])

    entry, [candidate] = _programs(image, tmp_path)

    assert entry["duration_seconds"] == 6
    assert [(track.number, track.start_frame, track.end_frame) for track in candidate.program.tracks] == [
        (2, 0, 150), (3, 150, 225), (4, 225, 450)]


def test_the_image_takes_the_album_of_the_tagged_copy_in_its_folder(tmp_path):
    image = _album(tmp_path)
    write_tagged_track(image.parent / "01 - Glass Orchard.mp3", seconds=2, encoder="libmp3lame", tags={
        "artist": "Rhys Calloway", "album_artist": "Hollow Pines", "album": "Vanishing Lines", "date": "2004",
        "genre": "Ambient", "title": "Glass Orchard", "track": "1/3"})

    entry = metadata.read_metadata_for_file(image)

    assert {key: entry[key] for key in ("album", "album_artist", "artist", "year", "genre")} == {
        "album": "Vanishing Lines", "album_artist": "Hollow Pines", "artist": "Rhys Calloway", "year": 2004,
        "genre": "Ambient"}


@pytest.mark.parametrize("make, reason", [
    (lambda root: _album(root, descriptor=False), "Its .mds descriptor is missing."),
    (lambda root: _album(root, [ImageTrack(150, audio=False)]), "The disc holds no audio tracks."),
    (lambda root: _album(root, sector_size=2448),
     "Its audio is stored with subchannel data (2448-byte sectors), which playback cannot read yet."),
])
def test_an_image_that_cannot_be_read_is_stored_with_a_readable_reason_and_no_tracks(tmp_path, make, reason):
    image = make(tmp_path)

    entry, [candidate] = _programs(image, tmp_path)

    assert entry["cd_image_problem"] == reason
    assert "duration_seconds" not in entry or entry["duration_seconds"] is None
    assert (candidate.source_kind, candidate.program.tracks, candidate.program.problems) == (
        "embedded", (), (f"CD image is not readable: {reason}",))


def test_an_mds_that_is_not_one_is_a_readable_reason(tmp_path):
    image = _album(tmp_path)
    image.with_suffix(".mds").write_bytes(b"not a descriptor")

    assert metadata.read_metadata_for_file(image)["cd_image_problem"] == (
        "Its .mds file is not an Alcohol 120% media descriptor.")


def test_ffmpeg_reads_a_cd_images_audio_tracks_as_cd_audio(tmp_path):
    from music_app.services.playback_pcm import read_native_audio
    from tests.py.lossless_formats_testing import decodes_cleanly

    image = _album(tmp_path, [ImageTrack(300, audio=False), *_TRACKS])

    codec, rate, seconds = read_native_audio(image)

    assert (codec, rate, seconds) == ("pcm_s16le", 44_100, 6.0)
    assert decodes_cleanly(image) == pytest.approx(6.0, abs=0.02)


def test_a_cd_image_is_its_folders_whole_disc_copy_of_the_tagged_album(tmp_path):
    from music_app.services.library import CUE_IMAGE_COPY_LABEL, Track, _same_folder_copy_groups

    folder = tmp_path / "Hollow Pines" / "Vanishing Lines"
    common = {"album": "Vanishing Lines", "album_artist": "Hollow Pines", "artist": "Hollow Pines", "year": 2004}
    mp3s = [Track(path=str(folder / f"0{number} - {title}.mp3"), title=title, track_number=number,
                  duration_seconds=seconds, **common)
            for number, title, seconds in ((1, "Glass Orchard", 2), (2, "Northern Hollow", 1), (3, "Copperfield", 3))]
    # The image's own row (its CUE tracks are its virtual tracks): unnumbered, as long as the copy.
    image = Track(path=str(folder / "Amberline.mdf"), title="Amberline", duration_seconds=6, **common)

    groups = _same_folder_copy_groups(str(folder), [*mp3s, image])

    assert [(label, [Path(track.path).name for track in tracks]) for _folder, tracks, label in groups] == [
        ("MP3", [Path(track.path).name for track in mp3s]), (CUE_IMAGE_COPY_LABEL, ["Amberline.mdf"])]


def test_an_images_length_is_its_sectors_to_the_frame_so_its_last_track_ends_where_its_audio_does(tmp_path):
    image = _album(tmp_path, [ImageTrack(100), ImageTrack(137)])

    entry, [candidate] = _programs(image, tmp_path)

    # Its length in whole seconds, as every file's (the stored track's length), and its exact frames.
    assert (entry["duration_seconds"], entry["cd_image_frames"]) == (3, 237)
    assert [(track.start_frame, track.end_frame) for track in candidate.program.tracks] == [(0, 100), (100, 237)]


def test_playback_refuses_an_image_it_cannot_read_with_its_reason_never_ffmpegs_guess(tmp_path):
    from music_app.services.playback_own_lossless import ffmpeg_input_arguments

    image = _album(tmp_path, descriptor=False)

    with pytest.raises(RuntimeError, match="CD image is not readable: Its .mds descriptor is missing."):
        ffmpeg_input_arguments(image)
