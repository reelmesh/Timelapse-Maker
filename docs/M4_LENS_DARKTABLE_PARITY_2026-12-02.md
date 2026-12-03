# Lens correction: darktable/Lensfun parity — 2 December 2026

The user included Lens Correction with darktable's lens module in mind. darktable samples the source at Lensfun-computed positions per output pixel, with distortion, transverse chromatic aberration (TCA, colour fringing) and vignetting each switchable, interpolation between calibrated focal lengths, auto scale, fine-tuning and automatic detection. This slice brings the same capabilities to Timelapse Maker. Branch `codex/ui-polish`.

## What changed

- **Interpolation between calibrated focal lengths** (port of Lensfun 0.3.4 `InterpolateDistortion`/`InterpolateTCA`: Hermite spline over neighbouring calibrations; outside the calibrated range the nearest calibration is used, as Lensfun does). The Lumix G Vario 45–200 at 51 mm now resolves from the 45/61/72 mm calibrations instead of "No calibration at this focal length".
- **Crop-factor and aspect handling like Lensfun** (`FindLenses` rules: usable when camera crop ≥ 0.96 × lens crop; normalised radius scales by lens/camera crop; any raster aspect is a full-sensor raster).
- **Vignetting correction** (Lensfun `pa` model, `InterpolateVignetting` over focal/aperture/distance; aperture from EXIF, distance 1000 as in darktable). Applied per source pixel in linear light before geometry, by the native worker (`--lens-vignetting`).
- **Colour fringing (TCA) correction** (`poly3`/`linear`): red and blue are sampled at their own radially scaled positions after distortion (`--lens-tca`).
- **Each correction switchable with a 0–200 % strength**: Distortion, Vignetting, Colour fringing; plus **Auto scale** (Lensfun `GetAutoScale` semantics, checked over every border direction) to hide empty borders.
- **Automatic detection**: importing a folder applies the single best-matching profile to each new clip (darktable default). Preference *Detect lens profiles* (`lens-auto-apply`, default on) turns it off. Ambiguous matches or missing metadata apply nothing; explicit choices and later edits are never overwritten by detection.
- Data: `timelapse_maker/data/lensfun/distortion.json` now also carries TCA, vignetting rows and focal ranges (0.9 MB → 2.5 MB; 1,533 lens groups).
- Settings (schema 16): `lens_distortion_strength`, `lens_vignetting_enabled`, `lens_vignetting_strength`, `lens_tca_enabled`, `lens_tca_strength`, `lens_auto_scale`. Older projects load with defaults; older saved profile snapshots carry no TCA/vignetting data and render as before. GUI, CLI and MCP accept the fields through the shared edit operation.

Not applicable: darktable's *embedded metadata* corrections read maker data from raw files. This app processes JPEG/PNG/TIFF/WebP, which cameras such as the G7 usually correct in-camera already.

## Verification

- Parity against the real liblensfun 0.3.4 (ctypes, `tests/test_lens_lensfun_parity.py`): 19,128 distortion, 10,962 TCA and 35,883 vignetting interpolation cases across the whole catalogue; largest coefficient difference 6.9e-6 (float32). Full-modifier comparisons at interpolated focal lengths (including cross-crop and portrait cases): coordinate error ≤ 4.5e-4 px, relative gain error ≤ 1.2e-7, auto scale equal or marginally larger (safe direction).
- Native: `tests/test_lens_color_native.py` (17 cases: linear-light vignetting reference ±1 LSB, bit-exact neutral settings, TCA edge movement vs per-channel reference, argument validation, flags require lens stages). Existing native suites unchanged: 60 + 66 + 188 pass (memory-failure probes excluded per the handoff).
- Lens suites 53 pass; GUI batches 26 + 20 (1 skip) + 128 pass; 476 fast tests pass. All guarded runs stayed under 920 MiB.
- A Lens-panel performance regression found during testing was fixed: resolving profiles for all ~180 lenses of a camera on every preview frame cost 336 ms and stalled playback; profiles are now resolved lazily for the selected lens only.

## Limits

- Vignetting is resolved at the first frame's aperture; aperture changes within a sequence are not re-resolved. Focus distance is fixed at 1000 (EXIF subject distance unused).
- Lens names use exact/alias matching, not Lensfun's fuzzy matching.
- With Lens active the geometry border is black; colour fringing at the very edge can sample a sub-pixel of black unless Auto scale is on.
- Vignetting adds one single-threaded pass per frame; TCA makes lens resampling roughly 2–3× slower. Playback with auto-detected profiles on real 4592×2584 photos passes the existing playback checks.
- AMD/HIP remains unqualified. Since 3 December, exports can run lens correction on CUDA: see [CUDA geometry](CUDA_GEOMETRY_2026-12-03.md).
