# Native renderer development — 26 November 2026

The [bounded parallelism update](BOUNDED_PARALLELISM.md) is implemented and installed in the local `foundation` build: up to six budget-admitted ProRes encoder threads and two ordered JPEG decoder slots for Deflicker analysis. Full 999-frame CPU export improves **545.3 → 235.1 s (2.32×)**; repeated analysis improves **about 77.2 → 35.3 s (2.19×)**. Final CUDA export takes **227.3 s**. All 2,997 full-export frames and analysis results match their respective baselines; installed analysis and CPU/CUDA checks pass. Charged peak stays **1283.172 MiB** with unchanged safeguards, no hard-limit/OOM/swap/guard stop, and verified cleanup/source integrity. **385 regression and 25 diagnostic checks pass** (one compiler-dependent test skipped; four intentional memory-failure probes excluded). Next improve stage-specific performance and broaden source/device coverage; AMD remains pending.

The earlier [4K ProRes/Deflicker profile](EXPORT_ANALYSIS_PROFILE.md) identifies **ProRes encoding at 73–74% of export time** and **full-resolution JPEG decoding at 76% of analysis time**. Two 999-frame 4K HQ exports match all production encoded packets and fully decode; installed/control/profile analysis samples and curves are identical. Charged peak stays **1282.5 MiB** with unchanged guards and no OOM/swap/guard stop. Cleanup and source/install integrity pass; 31 precision/cache and 25 diagnostic checks pass. No production code or quality setting changed. Next assess bounded encoder parallelism and bounded analysis decoding, then qualify export transitions and cancellation; AMD and broader source/platform coverage remain open.

The [larger-sequence/export qualification](LARGER_WORKLOADS.md) covers **all 11,023 distinct photos / 19 sequences**, corrected headless CUDA playback at **23.91–23.92 fps**, and **four 999-frame CPU/CUDA exports** (1080p H.264 and 4K ProRes HQ). All 57 fresh-worker comparisons, full output decodes and six fresh ProRes frame comparisons pass. Charged peaks stay **1284.023 MiB for playback / 1319.094 MiB for exports** under unchanged limits. The catalog's existing 20-minute deadline stopped the first batch safely; the remaining sequences passed in a second batch. No OOM, swap or memory-guard stop occurred; cleanup/source/install integrity passed. CUDA improves measured MP4 throughput by 14.5%, with no meaningful 4K ProRes advantage. Production/quality settings are unchanged; 31 precision/cache and 25 diagnostic tests pass. ProRes/analysis costs are now profiled in the follow-up above; the later export workflow deliberately pauses playback; GUI cadence, AMD and broader input/platform coverage remain separate gates.

The native renderer now provides the [reusable host GPU preview worker](GPU_PREVIEW_WORKER.md), with fused packed-RGB48BE correction/resizing, fixed request/resource limits and a retained device context across cache windows. The [local Flatpak candidate](FLATPAK_GPU.md) now packages the optional CUDA module and verifies app-scope containment; ordinary CPU playback remains the default.

The development app now uses `timelapse-render` when it is installed on PATH, explicitly selected, or built in `build-native/native/`. This is the first application-integrated C++ renderer, replacing the isolated assessment executable for exports. Python retains project/UI/job orchestration; pixel buffers stay in the worker. Proxy generation still calls the FFmpeg executable. The tracked 0.5.1 Flatpak has not changed.

## Deflicker analysis and correction

The [Deflicker processing foundation](DEFLICKER.md) now measures every trimmed source frame over the full image or a reference region, writes disk-backed brightness/confidence records, and derives a bounded rolling correction in exposure stops. Native stills, sparse caches and exports can apply the same 16-bit linear-light correction before geometry/retime. The installed tests cover exact pixel agreement, gradual exposure ramps, invalid data and cleanup. The approved Deflicker screen and project/queue integration are connected. Host cache delivery and the local CUDA Flatpak GUI are qualified separately; AMD and artistic acceptance remain open.

The internal `--analyze-luminance 1` CPU mode writes compact source-domain measurements. `--exposure-file` and `--exposure-start` apply a validated private correction file to native preview/cache/export commands. Bypass jobs attach neither flag. Files are bounded, atomic and disposable; see [file formats, color assumptions and pending integration](DEFLICKER.md).

## Clean-up flags (first version)

Contract: [CLEANUP_TOOLS.md](CLEANUP_TOOLS.md). Order: decode → colour management → Spots → exposure gains → Denoise → geometry with the Stabilize shift → Pan & Zoom → encode. All binary files share the 16-byte header `magic[8], u32 count, u32 stride` (little-endian) followed by little-endian doubles. Every flag is validated, and Curve/Stabilize files are read over their whole used range, before any output is created.

- **Exposure**: `--exposure-file` accepts `PTMEXPO1` (stride 8) or `PTMEXPO3` (stride 24, stops for R, G, B). Both are limited to ±4 stops. Only a single-channel curve on a geometry-free, denoise-free job uses the GPU exposure LUT; other jobs apply it on the CPU (this also fixes the earlier case where a geometry job with `--backend cuda` skipped the correction).
- **Channel analysis**: `--analyze-luminance 1 --channels-output PATH` also writes `PTMRGB01` (stride 32: log2 of the linear R, G, B means over the same unclipped samples as the luminance, then confidence). PATH must sit beside `--output`; it is published atomically just before the luminance file.
- **Motion analysis**: `--analyze-motion 1` (standalone CPU pass; `--crop-*` is the region, at least 16×16) writes `PTMMOTN1` (stride 24: `dx, dy, confidence`, frame 0 = `0, 0, 1`). Luma is averaged into integer cells (cell = ceil(side/1024) pixels; cell count m·2^k, m ∈ {1,3,5,7,9,15}, centred in the region), Hann-windowed, phase-correlated with libavutil `av_tx` and refined by a parabolic sub-cell peak. Confidence is the correlation peak height (0–1).
- **Stabilize**: `--stabilize-file PATH --stabilize-start N` (`PTMSTAB1`, stride 16: `dx, dy` per decode index, |d| ≤ 32768) or, for a still preview, `--stabilize-offset dx,dy`. It requires `--geometry-inverse/--geometry-source` (Python folds the fill zoom into the matrix). The shift is applied after the inverse matrix and crop handling, before Lens: the sample is `S(L(M·p + d))`. The decode index travels with each frame as frame metadata through the retime graph. CPU only: `auto` keeps the geometry on the CPU, `cuda`/`hip` are refused.
- **Spots**: `--spots "x,y,r;..."` (source pixels, centres at +.5, radius 0.5–200, at most 512) heals each disk on the RGB48 source by row and column linear interpolation from the ring at radius r+1, weighted toward the shorter span; a uniform or linear surround is reproduced exactly. Coordinates scale with `--decode-scale`.
- **Hardware decode**: `--hw-decode /dev/dri/renderDNNN` (only with `--decode-scale 2|4|8`, JPEG sequences) decodes on that node through VA-API (FFmpeg's `mjpeg_vaapi`). Each decode worker downloads the full NV12 frame (`vaGetImage`) and area-scales it on the CPU to the IDCT-lowres size, `ceil(w/scale) × ceil(h/scale)`, handing over 4:2:2 like the CPU decode; the Intel scaler is not used (it ignores its quality mode and lands 1.8–3.4 levels from both a box and a Lanczos reference). The first frame decides: no VA-API in the build, a device that will not open, or a JPEG the hardware refuses prints `decode_device=cpu reason=…` and continues with the CPU lowres decode; otherwise `decode_device=vaapi`. A failure on a later frame fails the job (the app then retries at decode scale 1). Never used for exports: the hardware returns 4:2:0, which would halve a 4:2:2 photo's vertical chroma at full size.
- **Denoise**: `--denoise-frames 3|5|7 --denoise-strength 0..1 [--denoise-breaks "i,j"]` (breaks: strictly increasing job decode indices 1..frames−1). Per pixel, each neighbour gets a biweight of its largest channel difference from the centre pixel, with cutoff `strength·4096` code values; strength 0 is an exact pass-through. The window plus two frames and the worker threads are admitted against `--memory-mib`, and refusal is an error. A still preview uses `--still-preview 1 --input <pattern> --start <first neighbour> --frames <window> --denoise-centre K` and outputs only frame K. Denoise is refused for playback caches and analysis passes.
- Capabilities add `exposure_channels`, `spots`, `motion_analysis`, `stabilize`, `stabilize_backend: "cpu"` and `denoise`.

Limits: translation-only Stabilize; no CUDA for Spots, Denoise or stabilized geometry; Denoise not in the playback cache; alpha sources are refused by Spots, Denoise and motion analysis.

## Prepared source playback

Play prepares a window of at most 24 frames around the current playhead, then reads one reduced RGB frame at a time on the existing image-job thread. Frames are distributed evenly across windows, with lengths differing by at most one frame, so a short final tail cannot starve preparation of the beginning when looping. Bounds are calculated directly from the frame index without allocating a window table. One background builder prepares the next window, including window zero while the final window plays. A shared decoder lock prevents native still/thumbnail jobs and window preparation from allocating source buffers concurrently. Source and Output share a GTK memory texture; unchanged crop guides reuse one render node. One frame is read ahead and presented on GTK's frame clock, with no burst to catch up after buffering. Preparation shows progress and can be cancelled. Pausing retains the cache; changing clips, rescanning, resetting or closing releases it. Reopening the application prepares a fresh cache.

`--preview-cache 1 --cache-mib N` uses the existing CPU decode/ICC/RGB48 filter path and atomic output handling. The private cache has a 32-byte versioned header and fixed-size RGB8 display frames, bounded to 1280 pixels per dimension and 5 GiB total. It preserves original source dimensions for crop coordinates. Display conversion matches the existing 16-bit PNG viewer; working/export precision remains 16-bit. This does not qualify HDR or calibrated display color.

Retime preparation now selects only source frames that the shared `TimingMap` actually displays. The optional internal `--preview-indices` argument is a strictly increasing list of relative source indices within one window of at most 24 frames; it is rejected outside cache mode. Image2 packets for other indices are read but not decoded or scaled. Selected frames retain the same full-resolution decode, ICC handling and Lanczos/RGB48 processing. The cache header counts stored frames, and the Python reader keeps a bounded index map for logical source reads. Export is unchanged; omitted preview images are not a substitute for full render validation.

Prefetch jumps directly to the next displayed source window, including across empty windows and the loop boundary. Speed edits retain valid cached pixels and update the timing map; seeking or editing into an omitted frame rebuilds that window. A source-browsing request can expand it to the full window. Slot accounting still reserves the full 24-frame size, so partial windows do not increase the existing disk, descriptor, worker or buffer limits. There is no frame table proportional to sequence duration and no change to project files or user settings.

Multi-frame caches from known 8-bit JPEG sources use two persistent native decoder slots, each with one codec thread. The consumer takes frames in source order and submits the next packet before processing the current image, overlapping decode and existing color/filter work. There are two bounded packet/frame slots plus one consumer frame, with codec-internal storage subject to the existing worker limits. This adds a fixed memory cost, not a growing queue. Full-resolution FFmpeg decoding, error recognition, ICC checks and output processing are unchanged. Other formats, high-bit-depth inputs, single-frame previews and exports retain their existing serial decode path. Failed or cancelled jobs join both threads and preserve atomic-output cleanup.

The worker checks each window's expected size before writing. The session reserves space for a full window, including the one being built, and evicts least-recently-used windows before exceeding 5 GiB. At most 128 windows, including the builder, may exist, bounding descriptors and cache metadata even for tiny images. Sequence length is no longer limited by fitting all display frames on disk. Seeking to an uncached window cancels an unrelated pending build and prioritizes the requested window. Cached windows validate header, geometry, frame count and exact file length; reads use one `pread`, with no whole-sequence mapping or pixel array. A cache-root lease protects the session against concurrent windows, and allows abandoned directories to be reclaimed after a crash. Source metadata must remain unchanged while a window is built; external edits to cached photos require a rescan. Original geometry must agree across windows. The lock and reader remain POSIX-specific.

This bounds playback pixel storage, not all application memory: catalog metadata scales with frame count, and GTK/driver allocations and reclaimable filesystem page cache are separate. Cold playback explicitly buffers when native decoding is slower than the requested frame rate. Earlier reduced-resolution and serial single-thread prototypes were not adopted; preparation overlaps full-resolution decoding with processing and omits undisplayed retime frames. Both Framing and Timing use this native cache; the separate proxy CLI still uses FFmpeg. See [measured playback results](PREVIEW_PERFORMANCE.md) for throughput, startup, RAM and remaining cadence limits.

## Implemented

- Direct FFmpeg 8 public library calls: image2 demuxing, decoding, filter graphs, encoding, muxing and end-of-stream draining. No FFmpeg/ffprobe child process is needed by the native worker.
- Existing crop, scale, FPS, retime presets and encoding presets are planned by the same Python operations used by the app. Saved per-sequence crops survive save/reopen and reach the renderer.
- Decoder range/colorspace metadata enters the filter graph, and its sink negotiates the encoder-supported ranges. This prevents full-range JPEG levels being mislabeled as limited-range ProRes. CPU filter graphs retain source precision until the chosen output format. ProRes HQ uses 10-bit 4:2:2; the new FFV1 MKV preset stores lossless 16-bit RGB. DNxHR HQ's pixel format is corrected to 8-bit 4:2:2. H.264/H.265/VP9 presets remain their existing 8-bit delivery formats.
- Optional CUDA and HIP modules share separable Lanczos-3 kernels, widening the sample footprint when reducing resolution. Processing uses 16-bit planar RGB, float intermediates and reusable device/staging buffers. Identity transforms and integer crops do not quantize to 8 bits.
- Decode, ICC conversion and encode remain on CPU; this is GPU **image processing**, not NVENC/AMF hardware encoding. Transfers are synchronous; no overlapping GPU pipeline is claimed.
- Sequential frame delivery applies backpressure. Decode, encode and filter thread counts are limited to two each. Selected frame counts bound input reading; missing starts, premature ends and changes in dimensions/pixel format fail the job.
- An exclusive temporary output in a private directory beside the destination is flushed and atomically renamed only after successful completion. Cancellation, corrupt input, unsupported codecs and callback failures preserve an existing destination. The parent cleans partial output even after killing an unresponsive worker.
- Session playback caches check write, flush and close errors before atomic publication, but skip `fsync`: they are disposable and may be rebuilt after a system crash. Exported media, still files and luminance analysis retain their durability barrier; project/preset saving is unchanged.
- Initial GPU failure can fall back to CPU in `auto` mode. An explicitly requested GPU or a failure after GPU processing starts fails visibly, rather than silently changing the processing path.

## Bounded timing graphs

Speed-node curves use the same integrated frame map for native preview, library export and the FFmpeg CLI fallback. Detailed graphs above 16,000 characters are passed through private temporary files instead of exceeding OS argument limits. The worker accepts `--filter-file` or `--gpu-filter-file` in place of the corresponding inline graph, requires a regular nonempty file no larger than 1 MiB, and rejects NUL bytes or duplicate inline/file forms. Runner cleanup removes the files and owned output directory on failure/cancellation. This transport changes no decode buffers or pixel precision. See `retime.py` and the Retime validation record for the fixed map/node limits.

## Build and select

Prerequisites: C++17 compiler, Meson/Ninja/pkg-config, LittleCMS development files (`lcms2 >= 2.16`) and FFmpeg 8 development libraries (`libavcodec >= 62`, `libavformat >= 62`, `libavfilter >= 11`, `libavutil >= 60`, `libswscale >= 9`). These are library dependencies, not just the `ffmpeg` command-line package.

```bash
meson setup build-native -Dnative_renderer=enabled -Dcuda=disabled --buildtype=release
meson compile -C build-native
build-native/native/timelapse-render --capabilities
python3 -m timelapse_maker.app
```

On the assessment machine, extracted development headers and local test libraries are retained in the ignored `build-native/sdk` directory, so clearing `/tmp` does not break the development app. For reconfiguration there, use `-Dpkg_config_path="$PWD/build-native/sdk/pkgconfig"`; a clean checkout still requires the prerequisites above. These local binary fixtures are not a vendored release dependency.

CUDA additionally requires the CUDA toolkit and driver development library. HIP requires ROCm and an architecture matching the target device:

```bash
meson configure build-native -Dcuda=enabled -Dhip=enabled -Dgpu_hip_arch=gfx1100
meson compile -C build-native
TIMELAPSE_BACKEND=cuda python3 -m timelapse_maker.app
```

The local CUDA 13.2 build uses `NVCC_CCBIN=/usr/lib64/rocm/llvm/bin/clang++` (Clang 20), without `--allow-unsupported-compiler`. PTX targets `compute_75` by default; set `-Dgpu_cuda_arch` for a separately tested target. The HIP module compiled for `gfx1100`; that is not a claim of hardware qualification or all-AMD compatibility.

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `TIMELAPSE_RENDERER` | discovery | Absolute worker path; `ffmpeg` explicitly chooses the legacy export path. |
| `TIMELAPSE_BACKEND` | `cpu` | `cpu`, `cuda`, `hip`, or `auto` (CUDA then HIP then CPU). |
| `TIMELAPSE_GPU_DIR` | beside development executable, otherwise installed library directory | Directory containing matching GPU modules and CUDA PTX. |
| `TIMELAPSE_MEMORY_MIB` | `4096` | CPU address-space / GPU cgroup plus data-allocation limits, RSS watchdog, geometry and individual-allocation guards. See the exact [memory contract](COLOR_AND_MEMORY.md). |
| `TIMELAPSE_VRAM_MIB` | `1024` | Owned GPU buffers plus a 128 MiB reserve; also checked against currently free device memory. Not a reservation against other apps. |

Native GPU/auto execution requires systemd 254+, a working user session and cgroup-v2 memory control. The runner creates a bounded user scope for each preflight/export; the worker verifies its effective limit before media/GPU initialization. Direct worker callers must arrange the same scope. Flatpak GPU/auto remains unavailable.

CPU is the default: the measured runs were close and CUDA used more host RAM. These single runs are not a definitive speed comparison. Backend selection currently uses environment variables; a preferences selector has not been added. `--capabilities` reports the actual loaded FFmpeg version, configuration, license string and available encoder names. A listed encoder is not a hardware availability guarantee.

## Precision and color boundary

The tested scope is integer SDR images. Sampling is in the source transfer domain, not a calibrated linear-light color pipeline. CPU FFmpeg scaling and our GPU Lanczos implementation need not produce identical resized pixels; GPU results are checked against an independent float64 reference instead.

Conventional embedded RGB/grayscale ICC profiles now convert to 16-bit sRGB before geometry, using LittleCMS. Output transfer/primaries and YUV matrix/range are explicit. Floating point, known PQ/HLG HDR, unsupported/changing profiles and managed transparency remain rejected. Opaque alpha-bearing RGB inputs are checked before alpha is discarded. Unprofiled inputs retain the original path. See [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md) for gamut, precision, profile and preview boundaries; managed export is not yet end-to-end managed display preview.

Kernel limits are established before media decoding. CPU jobs use RLIMIT_AS; GPU/auto jobs require a verified cgroup-v2 memory limit plus RLIMIT_DATA and RSS monitoring, since GPU virtual reservations make RLIMIT_AS unsuitable. Geometry checks remain an early guard. A worker ignoring a budget stop is terminated after two seconds and the parent cleans partial output. The GPU path still does not provide an instantaneous hard aggregate RSS cap. Very large images remain limited by geometry allowance and 32,768 pixels per dimension. Exact mechanisms, sanitizer behavior, probes and outstanding resource gates are documented in [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md).

## Validation

```bash
python3 -m pytest -q
PTM_TEST_GPU=cuda python3 -m pytest -q tests/test_gpu.py tests/test_native.py tests/test_memory_scope.py
# Run on actual AMD hardware, with a correctly targeted module:
PTM_TEST_GPU=hip python3 -m pytest -q tests/test_gpu.py tests/test_native.py tests/test_memory_scope.py
GSETTINGS_BACKEND=memory python3 -m pytest -q tests/test_workspace.py
```

Native media checks skip if no worker is built. GPU checks require explicit selection and access to real hardware. NumPy is required for numerical reference checks; Pillow is used for the ICC fixture. The GTK walkthrough requires a real Wayland display. A suite with these checks skipped does not qualify a native release.

On a real-photo check, the corrected CPU output matched the FFmpeg CLI decoded first frame exactly. The 115-frame CPU/GPU ProRes comparison measured 59.95 dB PSNR; their different processing order is not pixel-identical, and this is not a substitute for managed-color qualification.

The earlier native integration suite passed **127 tests**, with 8 device/display-dependent skips. Explicit CUDA testing passed **33 tests**; ASan/UBSan/LSan passed **26**, with the GPU-only test skipped. The native Wayland workflow passed **2 tests**. Existing GTK/GLib deprecation warnings remain. Those historical test/library records are in `benchmarks/engine/native-validation-2026-11-25.json`; current color/memory results are in [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md).

The tests cover full-range JPEG conversion versus the CLI reference, exact odd-coordinate 16-bit cropping, ProRes 10-bit output versus the existing FFmpeg graph, all five retime presets, source changes, incomplete sequences, unavailable encoders, output failures (including a real short-write via a file-size limit), budgets, GPU fallback, cancellation, forced termination and application save/reopen/render integration. GPU tests use all 65,536 levels, padded strides, random samples, a checkerboard, up/downsampling and repeated buffer reuse; maximum accepted error is one 16-bit level against the independent reference.

For ASan/UBSan/LSan, configure a separate `build-native-asan` with `-Db_sanitize=address,undefined -Dcuda=disabled -Dhip=disabled --buildtype=debug`, then select its executable via `PTM_TEST_RENDERER`. The local test used isolated matching sanitizer runtimes. LeakSanitizer must run outside the tracing sandbox. This instruments our worker; FFmpeg itself was not rebuilt with sanitizers. CUDA compute-sanitizer was not available.

`benchmarks/engine/native_benchmark.py` exercises the production planner/runner on a real sequence and a 1,150-frame repetition made from symlinks. Run it alone on an idle machine with `PYTHONPATH=.` and two positional arguments: a sequence JSON containing an ordered absolute `frames` list, and a new disposable output directory. `--counts 115` restricts the run to that frame count; the default is 115 and 1,150. It retains encoded validation movies; allow several GiB. It checks decoded frame counts, output dimensions and pixel format and samples worker RSS. The longer fixture tests streaming residency, not 1,150 distinct photographs. Recorded observations are in `native-results-2026-11-25.json` beside the harness.

### Recorded real-photo observations

| Backend | Frames | Elapsed | Peak worker RAM | Mid-run → final RAM |
| --- | ---: | ---: | ---: | ---: |
| CPU | 115 | 13.5 s | 145.4 MiB | 144.9 → 84.5 MiB |
| CUDA | 115 | 13.9 s | 404.0 MiB | 403.8 → 229.7 MiB |
| CPU | 1,150 | 146.4 s | 147.3 MiB | 147.3 → 147.3 MiB |
| CUDA | 1,150 | 148.1 s | 404.4 MiB | 404.2 → 248.0 MiB |

All four outputs contained the expected frame count at 1920 × 1080, ProRes 4:2:2 10-bit. Runs used 4592 × 2584 JPEGs on an i7-10850H and Quadro RTX 3000. A brief quality check and build reconfiguration overlapped parts of the long runs, so timing is indicative; the useful result is stable worker residency when frame count increases tenfold. RAM excludes the GUI and VRAM. It does not establish a universal memory bound.

## Installation and licensing

Meson installs the worker in `bin`, GPU modules in `libdir/timelapse-maker`, and uses an executable-relative search path for private FFmpeg libraries in `libdir/timelapse-maker/ffmpeg`. Linux RPATH is used so transitive FFmpeg libraries also resolve there. The build tree uses the selected pkg-config library directory. Meson does **not** copy arbitrary host FFmpeg dependencies into a release. Packagers must supply the pinned library set and its external dependencies.

A temporary staged installation successfully rendered on CUDA with all six FFmpeg libraries loaded from that private directory and PATH set to a nonexistent location. Those copied distribution libraries are local test fixtures, not an approved release bundle. Windows/macOS loader, filesystem, process and GPU integrations remain unported.

The foundation manifest now targets GNOME 51, builds a pinned FFmpeg 8.1.3 library set and explicitly requires `-Dnative_renderer=enabled`. CPU package and installed Wayland checks are documented in [PACKAGING.md](PACKAGING.md). CUDA/HIP modules are explicitly disabled in this initial Flatpak; their toolchains, driver access and extension dependencies still need packaging qualification. The tracked 0.5.1 bundle remains unchanged.

The tested libraries report **GPL version 3 or later**. MIT-licensed app source is compatible with GPL distribution; keep its existing copyright/license notices. A linked release using GPL FFmpeg must satisfy the GPL for the covered combined work, including corresponding source, dependency notices and reproducible build information. The repository's own MIT license has not been replaced. An LGPL-only FFmpeg build is a different possible dependency policy with a different feature/license review; we are proceeding toward a GPL-compatible distribution. [FFmpeg licensing guidance](https://ffmpeg.org/legal.html), [GNU compatible-license list](https://www.gnu.org/licenses/license-list.html), [GPL library FAQ](https://www.gnu.org/licenses/gpl-faq.html#IfLibraryIsGPL).

The first private library copy lacked H.264/H.265 even though the system FFmpeg executable supported them through a separate `libavcodec` installation. The final local test set uses that matching codec library; all delivery presets are explicitly tested. This is a packaging dependency, not something installing an encoder after the fact can always fix.

A license string alone is insufficient approval. The local distribution configuration enables numerous external libraries, including `libfdk-aac` and DeckLink; their exact patches/terms have not been audited. Do not redistribute that host build as our dependency. Select a controlled feature list, exclude incompatible/nonfree combinations, retain exact source/patches/build flags and audit transitive dependencies. The CUDA module uses the driver API and does not link or bundle `cudart`; this does not by itself settle SDK/driver licensing questions. Separating codec installation does not erase linking obligations or enable wrappers absent from the FFmpeg build. Codec patents and platform distribution rules are separate from open-source copyright licensing. [FFmpeg external-library guidance](https://ffmpeg.org/general.html#External-libraries).

## Foundation preflight and capability contract

`--capabilities` retains protocol 1 and the encoder-name list, adding `encoder_details[name].pixel_formats` and `preflight: true`. A null format list means FFmpeg supplies no static restriction; it does not prove a device can open. Hardware availability and geometry/profile/option constraints need a real open.

Appending `--preflight 1` to a normal native command decodes the first selected image, validates the source/color policy, configures the graph and optional GPU context, checks the requested pixel format, opens the actual encoder and writes the container header to a temporary **memory buffer**. It emits `preflight=ok` on success. No destination or job directory is created. Parent-folder access is checked, but future disk capacity/permissions/device availability cannot be reserved by this probe.

The GUI worker plans and preflights the whole native queue before rendering its first file. It reuses those planned commands, runs outside GTK's main thread, remains cancellable through the existing runner and reports failures in the log. One bad later job therefore cannot replace earlier exports during preflight. This is not a transaction across all completed exports: later-frame corruption or changing files/devices can still fail during rendering, and completed earlier files remain completed. All runtime validation stays active. Legacy CLI fallback remains explicit development compatibility and has no equivalent native preflight.

The foundation package uses an explicit codec/filter/decoder allowlist, with external x264/x265 library modules and runtime libvpx. It reports GPLv2-or-later instead of the local host fixture's GPLv3-or-later. Do not substitute host libraries when validating this package. See the foundation validation record for exact runtime commits, source hashes and test results.

The current M1 slice adds managed ICC export and Linux worker enforcement; [COLOR_AND_MEMORY.md](COLOR_AND_MEMORY.md) is the current contract. Capability JSON includes `icc_sdr`, `lcms_version`, `gpu_memory_policy` and now `still_preview`. The last field checks PNG encoder/image2pipe availability. These fields do not imply calibrated display output or a strict aggregate GPU memory cap.

## Early portability checks

The independent [portable-core target](PORTABILITY.md) tests shared geometry/resampling and headless Python operations without weakening the Linux renderer’s resource requirements. Windows/macOS matrix jobs are configured, not yet run. The new extreme-origin overflow guard leaves valid crop/resampling behavior unchanged.


## Bounded native still preview

`still_preview_command(source, destination, max_size=1280)` plans a literal single-image request through the same worker, decoder, ICC stage, CPU graph, memory limits and atomic output handling as export. It sets CPU processing, one frame and 16-bit RGB PNG (`--still-preview 1`), using the bundled PNG encoder/image2pipe muxer. This mode disables image2 filename-pattern interpretation, including for names containing `%`, and rejects incompatible frame/backend/encoder/pixel-format requests. `source_size=WxH` reports original coordinates independently of the reduced output. It rejects an output path that resolves to the source image. It does not run the FFmpeg executable.

The main viewer requests at most 1280 pixels on either axis, never enlarging ordinary inputs; dimensions are rounded and clamped to the engine's two-pixel minimum for extreme aspect ratios. It uses Lanczos reduction after color interpretation. Crop guides, bounds, numeric dimensions and saved edits remain in original source pixels. Source/output crop drawing remains a manual approximation of the reduced image, not a full-resolution final-render inspection mode.

A GTK request starts one background job; newer requests cancel the active runner and replace a single pending request. The next job starts only after the previous worker returns. Viewer and thumbnail jobs share a reusable single-thread executor, reducing per-thread allocator churn; the existing dispatcher still bounds work to one active job and the latest pending viewer request. A failed thread start cancels queued executor work before recovery; closing cancels the runner and shuts down the executor without blocking GTK. Generation checks discard stale results, including after switching projects or closing the window. The worker loads only the bounded PNG into GdkPixbuf off the GTK thread and removes its temporary files. These files live under a separate nested `previews/stills` directory so legacy proxy-cache pruning cannot remove an active still. GTK receives the resulting pixbuf; Python does not collect raw full-size frames or an entire sequence. Playback waits for a pending decode rather than continually cancelling every frame; no real-time frame-rate guarantee is claimed.

Temporary preview PNGs use compression level zero. This preserves all 16-bit decoded samples while trading a larger short-lived transport file for lower encoding/decompression cost. The 1280-pixel per-axis bound and single worker still apply; no persistent full-frame cache is added. Export encoding settings are unchanged.

The PNG transfer is 16-bit; GdkPixbuf/Cairo display is currently 8-bit sRGB-oriented. Embedded conventional ICC interpretation now agrees with export before preview reduction; actual display/compositor calibration is not qualified. Untagged inputs retain the export pipeline's existing assumptions. Scanning, project operations and metadata checks now run in background workers; the old Build Preview/Timing renderer still needs native-engine migration. Import/Sequences thumbnails and the filmstrip now use this same managed still path. A native worker is required for this path, including when legacy FFmpeg export fallback is selected.

Validation: 102 native/NVIDIA tests, 88 sanitizer tests (8 skipped), 197 SDK tests (25 skipped) and 199 installed Wayland tests (23 skipped), with four explicit memory-probe deselections in each suite. The suites overlap. See [the still-preview validation record](../benchmarks/engine/still-preview-validation-2026-11-25.json) for source/binary hashes and boundaries. No intentional memory-stop probes were rerun.

### Managed thumbnails and filmstrip

Import and Sequences cards request thumbnails when GTK draws them, and the filmstrip requests its eight representative frames the same way. Draw callbacks do no photo reads or decoding. These requests share the main viewer's single worker slot: a viewer request cancels a thumbnail and takes priority after the old worker exits. Interrupted thumbnails can retry; cancellation is never cached as a corrupt image. Pending requests deduplicate source paths and keep only lightweight widget references. Viewport intersection checks skip off-screen cards and hidden pages; scroll adjustments redraw newly visible thumbnails. Sequence changes remove obsolete filmstrip waiters. Project replacement and closing discard all pending requests and cached thumbnails.

The worker uses the same ICC conversion as export and reduces thumbnails to at most 220 pixels per axis. A 128-entry LRU cache shares images between both card views and the filmstrip; RGB/RGBA pixel storage is below 24 MiB, independently of frame count. This is a thumbnail CPU-cache bound, not a whole-application or GPU memory limit. GTK render surfaces, widgets, scan metadata, the main preview and the native worker have separate costs. No whole-sequence pixel arrays are retained. Failures occupy a cache entry with a tooltip explaining the error; reimporting/reopening clears them. External source edits likewise require a rescan/reopen to refresh cached thumbnails. Temporary images use the existing nested still directory and are deleted after loading.

See [thumbnail validation](../benchmarks/engine/thumbnail-validation-2026-11-25.json) for the follow-up tests and installed package. No new layout or editing controls are introduced by this migration.

### Background scanning and metadata

Folder enumeration now uses `os.scandir` and cooperative cancellation between entries and sequence groups. Discovery still covers the chosen folder and its immediate subfolders, with deterministic sequence ordering. The GTK catalog loader permits one active scan and one replaceable pending request. It captures an immutable project request, loads project JSON/checks missing folders off-thread, and applies a current result on the GTK loop. Failed imports/opens and cancelled requests preserve the displayed document; undo/redo may show the target project offline until its source rescan finishes. Sources relinked outside the import tree remain discoverable. The existing Import footer supplies scan status and cancellation without rearranging the workspace.

Selected-frame file size is read in the existing still worker. Source crop bounds are checked from fresh image headers in the save/export worker, rather than weakening validation through cached dimensions. Project saving keeps an immutable snapshot, performs the atomic write in one background job and only marks that snapshot saved. Subsequent edits remain dirty. New/Open and closing are blocked during a save; Save-then-continue rechecks unsaved edits before continuing. Export planning and destination creation run in the export worker as well.

The legacy Timing cache's per-frame metadata/freshness checks now use a separate single active/one pending lookup. Changed signatures and project generations discard stale lookups. The current source preview remains available while a cache lookup runs. Build Preview's freshness checks run in its existing worker; this does not qualify or replace its FFmpeg CLI renderer.

Cancellation cannot interrupt an operating-system call blocked on storage. Frame-path metadata still grows with catalog size. The later virtualized-card follow-up bounds live card widgets using GTK GridView/ListView factories; initial model construction and project snapshots still scale with catalog size. These changes do not establish an aggregate application memory limit. See [scan validation](../benchmarks/engine/scan-validation-2026-11-25.json).

### Virtualized catalog cards

Import and Sequences now use `Gtk.GridView` factories over a shared `Gio.ListStore`. GTK creates and rebinds a bounded pool of cards for the visible rows and its prefetch region. The clip picker uses `Gtk.ListView` over a `Gtk.SelectionFilterModel`, so it no longer creates a button for every included sequence. Export inclusion uses `Gtk.MultiSelection` independently of the `Gtk.SingleSelection` that tracks the viewed clip. The project still stores sequence references, not widget state.

Bind/unbind handlers refresh labels, checkboxes and thumbnail paths, and detach old thumbnail waiters. Drawing uses the currently bound item, so a late thumbnail cannot paint a previous sequence into a recycled card. Only viewport-visible images request native decoding; the existing 128-entry thumbnail cache remains. Card image sizing measures height from available width at 16:9, avoiding resize-triggered geometry feedback. Factory teardown disconnects callbacks and clears drawing functions.

Active-clip lookup is indexed, and project selection copying uses sets instead of nested list membership. Catalog references are reused between edits. These changes remove the quadratic cost of copying a large all-selected catalog. Model entries, frame paths, project snapshots and their serialization still scale with catalog size; this is bounded widget rendering, not an aggregate application memory cap.

The [virtualization validation record](../benchmarks/engine/virtualization-validation-2026-11-25.json) records a 10,000-sequence test using hard links to one tiny generated photograph. It measures live widgets and the GTK catalog commit, scrolls both grids and the clip picker, toggles/revisits export checkboxes, checks card proportions, and clears the catalog. This isolates catalog rendering and state retention; it does not qualify storage throughput, decoding a full-resolution real-photo catalog, or indefinite editing-history growth.
