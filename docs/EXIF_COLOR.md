# Explicit EXIF sRGB color tags — 28 November 2026

Follow-up: the [long combined-export repeat](LONG_EXIF_COLOR_EXPORT.md) now qualifies this installed renderer on full CPU/CUDA sequences, including exact previous-renderer pixel equality across all 3,822 output frames and unchanged resource safeguards. The original short qualification below remains separate evidence.

The longer combined-export campaign exposed missing primary and transfer tags in both separate and combined JPEG-source exports. The native encoder was copying unknown values from the working frame. Combined muxing was not dropping known tags.

All 1,998 originals in the P128 and P135 test sequences explicitly declare EXIF `ColorSpace=1`, interoperability R98 and EXIF 0230, with no embedded ICC profile. A header-only survey found no exceptions or errors. Each source is 4592×2584. [CIPA Exif 2.3, page 44](https://www.cipa.jp/std/documents/e/DC-008-2012_E.pdf) defines value 1 as sRGB.

The packaged FFmpeg 8.1.3 decoder exposes the declaration as the space-padded `ExifIFD/ColorSpace` frame-dictionary value; it does not map it into `AVFrame.color_primaries` or `color_trc`. The previous shared color stage read embedded ICC profiles only. Deflicker converted these unprofiled samples to RGB and selected a BT.709 output YUV matrix, but primary/transfer metadata remained unknown. A matrix alone does not identify the transfer curve.

## Implementation

The existing `ManagedColor::apply` path now recognizes explicit EXIF sRGB when no ICC transform applies. It labels the existing samples with BT.709 primaries and IEC 61966-2-1/sRGB transfer. There is no pixel conversion, additional frame buffer, new dependency, changed queue or increased resource budget. JPEG's source YCbCr matrix and range remain intact.

- Valid ICC profiles retain precedence and their existing conversion to working sRGB.
- Missing, uncalibrated and unsupported EXIF declarations retain existing metadata; no sRGB or BT.709 transfer default is invented.
- A conflicting decoder primary/transfer declaration fails explicitly.
- Effective primaries/transfer must remain consistent within an unprofiled sequence. A known-to-unknown change fails instead of silently applying the first frame's tags to the whole sequence.
- Combined clips retain their existing common-output metadata check. An incompatible known/unknown pair fails safely and preserves the prior destination.

This shared path covers native previews, analysis, correction and export. The `managed_srgb` diagnostic historically also counts Deflicker's RGB conversion; that log field alone is not evidence of an explicit ICC/EXIF declaration. The fix uses the source declaration, not that diagnostic flag.

## Qualification

The native assertion executable checks declaration parsing, contradictory decoder tags, compatible repeated application and preservation of source matrix/range. It is registered with Meson. Twenty new media integration checks pass across every current delivery codec, unknown declarations, ICC precedence, exact decoded pixels after metadata-only APP1 removal, sequence changes, and CPU/CUDA combined output with/without Deflicker.

The existing affected suite passes **405 checks**, including 16-bit precision, ICC conversion, Deflicker, playback, parallel processing and combined-export behavior. One compiler/loader-dependent fsync fault-injection case is skipped; four intentional memory-exhaustion cases are excluded. App charged memory peaks at 477.727 MiB during this regression run, with no limit events.

The sequential real-photo comparison uses eight originals from each sequence, independently cropped and trimmed, with Deflicker and final holds. Each CPU/CUDA run produces a 16-frame, 3840×2160, 24 fps ProRes HQ 10-bit combined export. Every decoded YUV sample matches the previous renderer exactly, and every combined frame matches the corresponding candidate separate-file reference. CPU and CUDA are compared against their respective baselines, not claimed mutually identical.

| Metadata | Previous renderer | Updated renderer |
|---|---|---|
| Primaries | Unspecified | BT.709 |
| Transfer | Unspecified | IEC 61966-2-1 / sRGB |
| YUV matrix | BT.709 | BT.709 |
| Range | Limited | Limited |
| Pixel format | yuv422p10le | yuv422p10le |
| Sample aspect | 1:1 | 1:1 |

The real-photo campaign completes in about 64 seconds. Peak app charged memory is **975.535 MiB**, aggregate RSS peaks at 790.805 MiB, host available memory stays above 20,562 MiB, and GPU-wide usage peaks at 311 MiB. No app swap, limit events, OOM or guard stop occurs. Sources are mounted read-only; the full 11,023-file inventory and SHA-256 hashes of all 16 selected originals match before/after. Private export and analysis scratch is removed.

Existing safeguards remain: app memory high/max 1280/2048 MiB, zero app swap, whole-group OOM handling, early diagnostic stop at 1536 MiB charged memory, 2 GiB aggregate RSS stop, 3 GiB host reserve, 512 MiB GPU free reserve, disk reserve, AC checks, bounded telemetry and deadlines. Heavy workloads execute sequentially; agents only perform independent code/header review and test authoring.

The local foundation payload is updated; all 35 tracked installed files are verified, with only the native renderer changed. All 20 focused checks pass again against the installed payload. Final cleanup confirms no native workers and GPU-wide memory back to 4 MiB. The exact installed payload, source hashes and reports are recorded in [the validation record](../benchmarks/engine/exif-color-validation-2026-11-28.json). Raw evidence is under `build-native-foundation/exif-color/`; the reproducible real-photo comparison is `benchmarks/engine/exif_color_benchmark.py` and must run inside the existing guards. Previously exported videos are not rewritten.

## Remaining limits

This recognizes decoded EXIF values, not a complete raw EXIF-schema validator: FFmpeg's flattened dictionary loses the original field type. It does not cross-check interoperability contradictions or add Adobe RGB/uncalibrated EXIF interpretation. ICC conversion remains authoritative. Calibrated display agreement, HDR/wide-gamut delivery, AMD and non-Linux qualification remain open. The later long repeat extends this short comparison but does not establish multi-hour repeated-job stability. No sanitizer repeat, intentional OOM probe, push, tag or release was performed for this change.
