# fpcalc (Chromaprint 1.6.2)

This folder carries `fpcalc`, the fingerprint program of the Chromaprint project (AcoustID), as that project
released it. The programs are unmodified. Album Haven runs the program as a separate process to make the
fingerprint of a song; it is not linked into Album Haven.

## What is here, and where it came from

Release 1.6.2 of https://github.com/acoustid/chromaprint, from
https://github.com/acoustid/chromaprint/releases/tag/v1.6.2. Each archive holds the one program.

| Program | SHA-256 of the program | Archive | SHA-256 of the archive |
|---|---|---|---|
| `windows-x86_64/fpcalc.exe` | `1fff0e00387ae96eb461f9913511e3adfd4f634cf80c67c761fc88f69027251e` | `chromaprint-fpcalc-1.6.2-windows-x86_64.zip` | `b74369726676670af3ab0eadff45f960cf969fdf4a87a971ba37eaf8d530e874` |
| `linux-x86_64/fpcalc` | `4dc7e0bc8fff76d07b15fd124d1fe45ed6b08cdd4d9aa14c6948524d4d7a9d96` | `chromaprint-fpcalc-1.6.2-linux-x86_64.tar.gz` | `c968ad4a0821592a79b158fb2e1f46cbe0a22a0a1dbc0743c67d68e75d15d2bb` |

Album Haven runs a program only when its SHA-256 is the one above
(`music_app/services/sound_fingerprint.py`). The Linux program is carried and pinned, and is not run by
Album Haven yet.

## Licences

- Chromaprint's own source code is under the MIT licence: `LICENSE-MIT.txt`.
- Chromaprint includes parts of FFmpeg, and the released programs have FFmpeg 8.0 linked in. FFmpeg is under
  the GNU Lesser General Public License, version 2.1 or later: `LICENSE-LGPL-2.1.txt`. The Chromaprint project
  states that, as a whole, Chromaprint should be considered licensed under the LGPL 2.1.

The release archives carry no licence file; the texts here are the MIT text of Chromaprint's `LICENSE.md` and
the standard text of the LGPL 2.1.

What is known about how the released programs were built comes from the project's build files at the release
tag (`package/build.sh`, `CMakeLists.txt`) and from `acoustid/ffmpeg-build` at tag `v8.0-1`:

- FFmpeg is a static, audio-only build of the FFmpeg 8.0 source, configured without `--enable-gpl`,
  `--enable-nonfree`, `--enable-version3` and without external libraries.
- The build names no FFT library. Chromaprint's build then takes the first it finds, and FFmpeg's own comes
  before FFTW in that order. That the released programs use FFmpeg's FFT is therefore inferred from that order
  and the linked FFmpeg; the build does not print its choice.

## Sources

- Chromaprint 1.6.2: `chromaprint-1.6.2.tar.gz` at the release above.
- The FFmpeg build scripts: https://github.com/acoustid/ffmpeg-build at tag `v8.0-1`.
- FFmpeg 8.0: https://ffmpeg.org/releases/ffmpeg-8.0.tar.gz

## Using your own build

The program is a separate file. To use a `fpcalc` you built yourself from those sources, replace the file and
change its SHA-256 in `music_app/services/sound_fingerprint.py`.
