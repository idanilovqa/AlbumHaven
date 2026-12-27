# Bundled barcode reader and QR code writer

These unmodified files read product barcodes from the camera, and draw the QR code that opens the scanner on a phone,
in the browser. Neither sends anything anywhere.

| File | Package | Version | Wrapper license | Decoder library |
|---|---|---|---|---|
| `reader.js` | `zxing-wasm` (`dist/iife/reader/index.js`) | 3.1.9 | MIT | — |
| `zxing_reader.wasm` | `zxing-wasm` (`dist/reader/zxing_reader.wasm`) | 3.1.9 | MIT | ZXing-C++, Apache-2.0 |
| `writer.js` | `zxing-wasm` (`dist/iife/writer/index.js`) | 3.1.9 | MIT | — |
| `zxing_writer.wasm` | `zxing-wasm` (`dist/writer/zxing_writer.wasm`) | 3.1.9 | MIT | ZXing-C++, Apache-2.0; Zint, BSD-3-Clause |

Source: <https://github.com/Sec-ant/zxing-wasm> and <https://github.com/zxing-cpp/zxing-cpp>.
The wrapper's license is in `LICENSE`. ZXing-C++ is licensed under the Apache License 2.0:
<https://github.com/zxing-cpp/zxing-cpp/blob/master/LICENSE>.

They come from the npm package with this integrity hash:

- `zxing-wasm@3.1.9`: `sha512-JcAPYEebzxAg739eg3d3x9CQEFFDL/kjeFExjAT976w2ULqdOz5spxSZhi+QC/Ge8vF6Q8jGHhNsjGtoNSeu/Q==`

The package's default fetches the `.wasm` file from a public CDN. The app overrides that so the files
are served from this folder.
