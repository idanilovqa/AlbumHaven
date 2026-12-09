# Bundled audio decoders

These unmodified builds decode streamed audio in every client.

| File | Package | Version | Wrapper license | Decoder library |
|---|---|---|---|---|
| `mpg123-decoder.min.js` | `mpg123-decoder` | 1.0.3 | MIT | mpg123, LGPL-2.1 |
| `flac-decoder.min.js` | `@wasm-audio-decoders/flac` | 0.2.11 | MIT | libFLAC, BSD-3-Clause |
| `ogg-opus-decoder.min.js` | `ogg-opus-decoder` | 1.7.5 | MIT | libopus, BSD-3-Clause |
| `ogg-vorbis-decoder.min.js` | `@wasm-audio-decoders/ogg-vorbis` | 0.1.20 | MIT | libvorbis and libogg, BSD-3-Clause |

Source: <https://github.com/eshaz/wasm-audio-decoders>, <https://www.mpg123.de/>,
<https://opus-codec.org/> and <https://xiph.org/vorbis/>.
The full license for mpg123 is in `LICENSE-LGPL-2.1.txt`.
Each file loads separately, so it can be replaced with a compatible build.
Only the trailing source map comment was removed.
The Opus and Vorbis builds load only when a song in their codec first plays.
They come from the npm packages with these integrity hashes:

- `ogg-opus-decoder@1.7.5`: `sha512-08WfRbuBBew1H63PqQ3zj2B/J0Eh9ISfNOTi+Dk6vuXmkBGSx8BiPJGOJ470EYeKezTa7/GhOAwHe3XlXwOZMw==`
- `@wasm-audio-decoders/ogg-vorbis@0.1.20`: `sha512-zaQPasU5usRjUDXtXOHYED5tfkR4QMXd+EH3Nrz1+4+M5pCsdD+s9YxJqb0oqnTyRu/KUujOmu5Z/m/NT47vwg==`

AAC is decoded by the browser's own decoder (WebCodecs), so no AAC decoder is bundled. A browser
that cannot run the FLAC build (no WebAssembly) decodes FLAC with WebCodecs where it can.
