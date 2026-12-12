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

WavPack and TTA decode with these packages, each an unmodified copy of its npm package's files in a
folder of its own (its licenses beside it). They load only when a song in their codec first plays.

| Folder | Package | Version | Wrapper license | Decoder |
|---|---|---|---|---|
| `decode-wavpack/` | `@audio/decode-wavpack` | 2.0.0 | BSD-3-Clause | libwavpack, BSD-3-Clause |
| `decode-tta/` | `@audio/decode-tta` | 2.0.0 | MIT | an original JavaScript decoder written from the BSD-3-Clause TTA reference (`LICENSE.ttadec`) |

Source: <https://github.com/audiojs/decode> and <https://www.wavpack.com/>. Neither package bundles
GPL or LGPL code. Their integrity hashes:

- `@audio/decode-wavpack@2.0.0`: `sha512-4zekpAQ84pZe2QhEwEKdoqb06XkyhERl7i3HOyAfMSozbQCRjRIK5rzTml5SHOGXQTGHY/0eirz17mJ6jKzjhQ==`
- `@audio/decode-tta@2.0.0`: `sha512-kJ7h2EUfWAwAidvP0+LbTzY6ivz3x03Qbpo9M+h3b9/F2VOTtEP/SAIV+FQLfDh9r5R5lzppvGB4lxg1Bp2hsQ==`

AAC is decoded by the browser's own decoder (WebCodecs), so no AAC decoder is bundled. A browser
that cannot run the FLAC build (no WebAssembly) decodes FLAC with WebCodecs where it can.
