# Development baseline — 25 November 2026

This freezes the first complete release scope and separates evidence from planned capabilities. Execution order is in [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md); approved references and acceptance scenarios are indexed in [design/README.md](design/README.md).

## Scope and qualification matrix

| Area | First complete Linux release requirement | Qualification at the captured baseline |
| --- | --- | --- |
| Desktop | Current stable GTK/libadwaita, Wayland only | GNOME 51 SDK: GTK 4.24.1 / libadwaita 1.10.0; upstream GTK 4.24.2 patch remains to adopt |
| Still images | Numbered JPEG, PNG, TIFF and WebP sequences; fixed geometry per clip | Integer SDR input; single still image per file. Multipage TIFF/animated WebP metadata is not a promise of page/animation editing |
| Color | Managed conventional embedded ICC SDR; qualified unprofiled-image assumptions; preview/export agreement | Embedded ICC, HDR transfer and floating point are explicitly rejected until the managed path is tested |
| Precision | Preserve 16-bit intermediates and supported high-bit-depth output | Exact 16-bit FFV1 and 10-bit ProRes fixtures; no HDR claim |
| Delivery | H.264 MP4, H.265 MP4, VP9 WebM, ProRes HQ MOV, DNxHR HQ MOV, FFV1 MKV | H.264/H.265/VP9/DNxHR current presets are 8-bit; ProRes 10-bit; FFV1 16-bit RGB. Alpha/output compatibility must be qualified separately |
| CPU | Bounded streaming, cancellation, atomic output replacement | Sequential reference path; two codec/filter threads. Geometry estimate is not an enforced aggregate RAM ceiling |
| NVIDIA | Qualified CUDA image processing; CPU fallback where supported | Quadro RTX 3000, driver 620.70.06; 16-bit crop/Lanczos tested. Encoding/decoding remain CPU |
| AMD | Qualified HIP on declared Linux hardware | Module compiled only. User will provide an AMD Linux machine later; hardware gate remains open |
| Other systems | Portable core, later Windows/macOS releases | No platform qualification yet; macOS GPU backend remains future work |
| Automation | Shared operations for GUI, CLI and local MCP | Introduced in M2, expanded alongside each tool; no separate editing implementations |

RAW development, HDR/float, audio, multitrack compositing and remote rendering remain outside the first-release boundary. All approved Framing, Timing, Export, Preferences and project/relink interactions remain included.

## Preserved starting state

The checkout started at Git HEAD `8381d6b` with substantial uncommitted native/UI development. Before this foundation change, 87 tracked/untracked non-ignored source files were preserved in the local ignored `build-native-foundation/baseline/source-before-foundation.tar.gz`, alongside `working.patch` and a per-file SHA-256 manifest. This is a local recovery checkpoint, not a published release or replacement for reviewed Git commits.

The baseline rerun returned **127 passed, 8 skipped**. The skips are device/display-dependent and do not count as qualification. Existing historical CPU/CUDA/sanitizer/Wayland evidence is in `benchmarks/engine/native-validation-2026-11-25.json`; full-job timing/RSS observations are in `native-results-2026-11-25.json`. Those are individual runs on declared hardware, not throughput guarantees.

Supplied-photo inventory previously recorded 19 sequences / 11,023 frames. The benchmark sequence uses 115 photographs at 4592×2584; the long run repeats those through symlinks to 1,150 frames. Tests generate disposable media; originals must remain untouched. Inventory paths live outside the repository and are not a portable test dependency.

## Repeatable checks

```sh
python3 -m pytest -q
PTM_TEST_GPU=cuda python3 -m pytest -q tests/test_gpu.py tests/test_native.py
GSETTINGS_BACKEND=memory python3 -m pytest -q tests/test_workspace.py
```

GPU and desktop commands require real device/display access. See [NATIVE_RENDERER.md](NATIVE_RENDERER.md) for local native/sanitizer builds and [PACKAGING.md](PACKAGING.md) for the pinned dependency build and package checks. A missing native worker must fail package qualification rather than turn integration coverage into skips. Clean-build, SDK and package evidence for this foundation belongs in `benchmarks/engine/foundation-validation-2026-11-25.json`.

At this captured baseline, open M1 gates were managed SDR/ICC, aggregate resource enforcement, runtime GTK patch adoption, actual AMD, packaged GPU backends, and early non-Linux core builds. Keep these distinct from the baseline and CPU package/preflight work.

## Foundation validation outcome

The repeatable SDK CPU build/check script passed **141 tests, 8 skipped**. The installed `foundation` branch passed **142 tests, 7 skipped**, including the real Wayland import/crop/save/reopen test. Local NVIDIA/native checks passed **47 tests**; worker ASan/UBSan/LSan checks passed **40 tests, 1 GPU skip**. These suites overlap and must not be added together. Full results, source/library/binary hashes, runtime commits and remaining limits are in [the foundation record](../benchmarks/engine/foundation-validation-2026-11-25.json). Hosted CI is configured, not yet run remotely.

Subsequent M1 work implements managed ICC export and process memory limits/watchdog. The captured matrix/results above are historical; see [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md) for current behavior and remaining strict-GPU/display-color gates.

The subsequent GTK patch validation adopts app-private GTK 4.24.2, preserves runtime libadwaita 1.10.0 and passes installed Wayland checks. See [PACKAGING.md](PACKAGING.md) and `benchmarks/engine/gtk-validation-2026-11-25.json`; the captured matrix above remains historical.
