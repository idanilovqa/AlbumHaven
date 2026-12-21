"""A classical title's key in any naming system is one key (matcher 12).

English letters with sharp and flat in words or signs, German (H is B natural, B is B flat, -is sharp, -es/-s
flat, Dur and Moll), fixed-do solfege in Italian, Spanish, Portuguese and French (ut, re, dièse, bémol, majeur),
Russian, Dutch and Scandinavian, and Japanese read as one key: tonic, accidental and mode. A missing mode agrees
with either mode; another tonic, accidental or stated mode is another key. A work's genre and number words in
another language ("Symphonie no.", "Sinfonie Nr.") agree too. Generic work titles; nothing calls MusicBrainz.
"""
from __future__ import annotations

import pytest

from music_app.services.musicbrainz_musical_keys import musical_key
from music_app.services.musicbrainz_track_order import same_track_title

D_MAJOR = ("d", "", "major")


@pytest.mark.parametrize("title, key", [
    ("Symphony No.2 in D major, Op.36", D_MAJOR),
    ("Sonata in C sharp minor", ("c", "sharp", "minor")),
    ("Sonata in C# minor", ("c", "sharp", "minor")),
    ("Concerto in E-flat major", ("e", "flat", "major")),
    ("Concerto in E\u266d major", ("e", "flat", "major")),
    ("Concerto in Eb", ("e", "flat", None)),
    ("Quartet in F\u266f minor", ("f", "sharp", "minor")),
    # German
    ("Sinfonie Nr. 2 D-Dur", D_MAJOR),
    ("Sonate fis-Moll", ("f", "sharp", "minor")),
    ("Konzert Es-Dur", ("e", "flat", "major")),
    ("Konzert As-Dur", ("a", "flat", "major")),
    ("Messe h-Moll", ("b", "", "minor")),
    ("Konzert B-Dur", ("b", "flat", "major")),
    ("Trio Cis-Dur", ("c", "sharp", "major")),
    ("Sonate Des-Dur", ("d", "flat", "major")),
    # Fixed-do solfege
    ("Sinfonia n. 2 in Re maggiore", D_MAJOR),
    ("Concerto in Si bemolle maggiore", ("b", "flat", "major")),
    ("Sonata in Fa diesis minore", ("f", "sharp", "minor")),
    ("Sinfonía n.º 2 en Re mayor", D_MAJOR),
    ("Concierto en Do sostenido menor", ("c", "sharp", "minor")),
    ("Sinfonia n.º 2 em Ré maior", D_MAJOR),
    ("Symphonie no. 2 en Ré majeur", D_MAJOR),
    ("Symphonie no. 5 en Ut mineur", ("c", "", "minor")),
    ("Concerto en mi bémol majeur", ("e", "flat", "major")),
    ("Sonate en fa dièse mineur", ("f", "sharp", "minor")),
    # Russian
    ("Симфония № 2 ре мажор", D_MAJOR),
    ("Концерт ми-бемоль мажор", ("e", "flat", "major")),
    ("Соната фа-диез минор", ("f", "sharp", "minor")),
    ("Соната ля минор", ("a", "", "minor")),
    # Dutch and Scandinavian
    ("Symfonie nr. 2 in D groot", D_MAJOR),
    ("Sonate in cis klein", ("c", "sharp", "minor")),
    ("Symfoni nr. 2 D-dur", D_MAJOR),
    # Japanese
    ("交響曲第2番 ニ長調", D_MAJOR),
    ("ピアノ協奏曲 変ホ長調", ("e", "flat", "major")),
    ("ソナタ 嬰ハ短調", ("c", "sharp", "minor")),
])
def test_each_naming_system_reads_as_one_key(title, key):
    assert musical_key(title) == key


@pytest.mark.parametrize("title", ["La Mer", "Do You Remember", "Re: Lantern Road", "Si Tu Vois", "The Cure",
                                   "Ab Ovo", "Track in A Box", "Es war einmal", "Fa Fa Fa"])
def test_words_that_only_look_like_notes_are_no_key(title):
    assert musical_key(title) is None


def test_the_german_b_is_b_flat_and_h_is_b_natural():
    assert musical_key("Konzert B-Dur") == musical_key("Concerto in B flat major")
    assert musical_key("Messe h-Moll") == musical_key("Mass in B minor")
    assert musical_key("Messe h-Moll") != musical_key("Messe b-Moll")


@pytest.mark.parametrize("local, remote", [
    ("Symphony No.2 in D, Op.36: I. Adagio molto - Allegro con brio",
     "Symphonie no. 2 en Ré majeur, op. 36: I. Adagio molto - Allegro con brio"),
    ("Symphony No.5 in C minor, Op.67: II. Andante con moto", "Symphonie no. 5 en Ut mineur, op. 67: II. Andante con moto"),
    ("Symphony No.4 in B flat, Op.60: II. Adagio", "Sinfonie Nr. 4 B-Dur, op. 60: II. Adagio"),
    ("Symphony No.2 in D, Op.36: II. Larghetto", "Симфония № 2 ре мажор, соч. 36: II. Larghetto"),
])
def test_titles_naming_one_work_in_one_key_agree(local, remote):
    assert same_track_title(local, remote)


@pytest.mark.parametrize("local, remote", [
    ("Symphony No.2 in C major, Op.36: II. Larghetto", "Symphonie no. 2 en Ré majeur, op. 36: II. Larghetto"),
    ("Symphony No.2 in D major, Op.36: II. Larghetto", "Symphonie no. 2 en Ré mineur, op. 36: II. Larghetto"),
    ("Symphony No.4 in B, Op.60: II. Adagio", "Sinfonie Nr. 4 B-Dur, op. 60: II. Adagio"),
    ("Symphony No.2 in D major, Op.36: II. Larghetto", "Symphony No.2 in D minor, Op.36: II. Larghetto"),
    ("Symphony No.4 in B flat, Op.60: II. Adagio", "Symphony No.4 in B flat, Op.60: III. Allegro vivace"),
])
def test_another_tonic_accidental_mode_or_movement_is_another_title(local, remote):
    assert not same_track_title(local, remote)
