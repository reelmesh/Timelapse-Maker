# Native engine assessment harness

This is an isolated benchmark, not an application engine. It does not change projects, source photographs, the GTK UI, or the shipped renderer. Results and interpretation are in [the engine assessment](../../docs/ENGINE_ASSESSMENT.md).

## Reproduce

Run from the repository root on Linux. Requirements: Python with NumPy, psutil and PyGObject/GdkPixbuf; FFmpeg/ffprobe with `prores_ks`; GCC, Rust, CUDA and HIP development toolchains. The recorded GPU is an NVIDIA Quadro RTX 3000 (`sm_75`). The current build is intentionally specific to that host: even CPU executables link the CUDA shared runtime. It is not a portable packaging recipe.

```bash
RUSTC=/path/to/rustc bash benchmarks/engine/build.sh /tmp/ptm-engine-bench
python3 benchmarks/engine/selfcheck.py /tmp/ptm-engine-bench
python3 benchmarks/engine/run.py \
  --source /path/to/timelapse_test_images \
  --work /tmp/ptm-engine-bench \
  --results /tmp/assessment-results.json --gpu
python3 benchmarks/engine/diagnostics.py \
  --source /path/to/timelapse_test_images \
  --work /tmp/ptm-engine-bench \
  --results /tmp/assessment-diagnostics.json
```

The fixture selector expects the reviewed 115-frame sequence beginning at 1290001, 4592 × 2584. Diagnostics use those dimensions explicitly. Use an empty disposable work directory: generated files there are overwritten, export movies are deleted after validation. Do not point `--work` at source photographs. The harness never modifies the source folder. It stores only a decoded source frame, a derived 8K frame, small comparison outputs and one export at a time. Allow about 1 GiB free workspace, plus installed toolchains. `/tmp` is RAM-backed on the assessment machine, so it is unsuitable for retaining whole raw sequences.

Without `--gpu`, the main suite runs CPU tests; the build still needs CUDA, and `diagnostics.py` needs NVIDIA hardware. The HIP build targets `gfx1100` solely to verify compilation; it is not tested on an AMD card.

The recorded ordinary self-check passed 48 cases. The attempted sanitizer build did not run: the host compiler links to missing ASan/UBSan runtime libraries. Install compatible runtimes before using the optional sanitizer command; no sanitizer pass was claimed for that initial run. The [direct-library follow-up](DIRECT_LIBRARIES.md#sanitizers) subsequently supplied isolated runtimes and passed targeted checks.

The local assessment uses Rust 1.100.0 (LLVM 23.1.5), GCC 16.2.1, CUDA 13.2.51 and HIP 7.1.52802 (Clang 20). CUDA is compiled with `--allow-unsupported-compiler` because of the host compiler; do not treat this as a supported release toolchain. CPU builds use native host instructions and are not redistributable binaries. Floating-point contraction is disabled; fast-math is not enabled.

## What is timed

- Same radial inverse mapping, center crop and bilinear RGB8 interpolation in C++ and safe Rust CPU loops. One input/output allocation per process, disjoint rows across 1/6/12 threads. Both launch threads per frame; neither has a persistent pool.
- Both hosts invoke the **same CUDA C++ kernel through the same C ABI**. This compares host integration, not competing GPU kernel languages. The GPU timer includes synchronous pageable host-to-device transfer, execution/synchronization and device-to-host transfer. Context/allocation startup is included in process wall time but outside per-frame timings.
- Three trials, alternating host order, 24 frames each. Per-frame summaries exclude the first frame of each trial. RAM is sampled every 10 ms across all pipeline processes; shared pages can be counted more than once and brief peaks may be missed. Python benchmark-driver memory and OS file cache are excluded.
- Real sequence exports decode JPEG → RGB24 → transform → RGB24 → ProRes 422 standard, 1080p/24 fps. Two codec threads per FFmpeg process; the first suite leaves FFmpeg filter threading automatic. Diagnostics separately cap it at one thread.
- The existing application export is a contextual baseline, with its own crop/scale and ProRes HQ settings. Its image operations and profile differ; it is **not** an equivalent-workload Rust/C++ comparison.
- 1,000 cached CPU frames and 1,150 sequential JPEG frames (the 115-frame sequence repeated ten times) check residency. File-cache warmth, laptop load and thermal behavior are uncontrolled. These are local exploratory trials, not isolated laboratory or cold-disk measurements.
- Preview measurements time the existing GdkPixbuf decoder on 20 spaced frames at full and 960 × 540 target sizes. They do not measure input-to-display latency, GTK responsiveness or cached-proxy playback.
- SIGTERM tests check process exit and NVIDIA process-memory release. They do not establish cooperative in-process cancellation or recovery of partially written exports.

## Checks

The main script asserts an independent NumPy float32 reference at 4,101 positions (including corners and center), and compares all output channels across Rust/C++/CUDA. The allowed error is one 8-bit code value; actual observed differences are in the results. All real exports are checked with ffprobe for dimensions and frame count. Invalid dimensions and truncated input must fail. `selfcheck.py` exercises tiny/odd images, upscaling, more workers than rows, streaming and invalid inputs.

Optional C++ AddressSanitizer/UndefinedBehaviorSanitizer check:

```bash
g++ -O1 -g -std=c++17 -ffp-contract=off -pthread \
  -fsanitize=address,undefined -fno-omit-frame-pointer \
  benchmarks/engine/bench.cpp -L/tmp/ptm-engine-bench -lptm_gpu \
  -Wl,-rpath,/tmp/ptm-engine-bench -o /tmp/ptm-engine-bench/cpp-sanitized
python3 benchmarks/engine/selfcheck.py /tmp/ptm-engine-bench --sanitized
```

The bilinear RGB8 kernel is an assessment fixture. It is **not production resampling, lens calibration or color processing**. In particular, it does not prove quality for linear-light processing, 16-bit TIFF, HDR, wide gamut, alpha, RAW, strong minification or temporal effects. The 8K source is an upscaled real photo: useful for memory/transfer sizes, not a new high-detail image-quality fixture.

## Isolated Rust toolchain used for this run

No system Rust installation was changed. Official release archives dated 2026-11-12 were checked against `https://static.rust-lang.org/dist/channel-rust-stable.toml`, then installed with their bundled scripts using `--prefix=/tmp/ptm-rust --disable-ldconfig`:

| Archive | SHA-256 |
| --- | --- |
| `rustc-1.100.0-x86_64-unknown-linux-gnu.tar.xz` | `f1d0b1dec81dab6f523cd098507763487b0d4bd7fd2c87582f154128719be03b` |
| `rust-std-1.100.0-x86_64-unknown-linux-gnu.tar.xz` | `4591b6486594ded52ecd6135db95bf9355bbd3ca7a380888b141528bbcf9a5d4` |

Archive base URL: `https://static.rust-lang.org/dist/2026-11-12/`. A later stable manifest may change; use the versioned archives and hashes above to reproduce this toolchain.

A focused follow-up separates filter/packet queue controls from input probing. It writes a separate result file and needs no GPU execution:

```bash
python3 benchmarks/engine/diagnostics.py \
  --source /path/to/timelapse_test_images \
  --work /tmp/ptm-engine-bench \
  --results /tmp/queue-diagnostics.json --queues-only
```

This follow-up is exploratory: one trial per configuration by default, with FFmpeg debug logs filtered to stream-probing summaries and per-process RSS peaks. The recorded default/input-queue/probe controls each have one trial. Output-queue limiting was then repeated three times with `--queue-mode mux-cap --queue-repeats 3`, writing `mux-diagnostics-2026-11-25.json`. These controls do not replace the three-trial Rust/C++ comparison.

The [direct-library follow-up](DIRECT_LIBRARIES.md) benchmarks a privately bundled C++/FFmpeg library executable against the same bounded CLI pipeline, including decoded-frame equivalence, cooperative cleanup and native sanitizer checks.

## Application renderer follow-up

`native_benchmark.py` benchmarks the integrated `native/` worker through the application planner and runner, unlike the isolated prototypes above. See [the native guide](../../docs/NATIVE_RENDERER.md) for its invocation, precision tests, results and release limits.

### Installed real-photo GUI probe

`gui_catalog_benchmark.py` exercises the installed application on Wayland: whole-folder import, both card grids, first/middle/last previews in every sequence, repeated sequential and rapid scrubbing, playback, crop/save/reopen and New Project cleanup. It uses the supplied 19-sequence JPEG fixture, including the 115-frame sequence starting at 1290001. It imports the installed `/app` Python modules; it does not benchmark a source checkout accidentally placed on `PYTHONPATH`.

Run the sampler/guard self-check first. From the repository root, with the development Flatpak installed and the existing runtime-compatible test environment available:

```bash
python3 benchmarks/engine/gui_catalog_benchmark.py --self-check
photo_source=/absolute/path/to/timelapse_test_images
probe_output="$PWD/build-native-foundation/real-photo-new-run"
flatpak run --user --nofilesystem=home \
  --filesystem="$PWD" --filesystem="$photo_source:ro" \
  --env=GSETTINGS_BACKEND=memory \
  --env=TIMELAPSE_RENDERER=/app/bin/timelapse-render \
  --env=TIMELAPSE_MEMORY_MIB=2048 \
  --command=sh io.github.reelmesh.PyTimelapseMaker//foundation \
  -c 'cd /tmp; export XDG_CACHE_HOME="$1"; shift; exec "$@"' sh "$probe_output/cache" \
  "$PWD/build-native-foundation/test-env/bin/python" \
  "$PWD/benchmarks/engine/gui_catalog_benchmark.py" \
  --source "$photo_source" --output "$probe_output" --cycles 6
```

Use a **new output directory outside the photographs**, on disk rather than a RAM-backed temporary filesystem. The source override is read-only; before/after filename/size/mtime/inode inventories must agree. This is not a file-content hash test. The probe samples GUI and recursive child RSS every 50 ms, including subprocesses owned by worker threads. It requests cancellation above 2 GiB aggregate RSS or below 3 GiB host available RAM, with operation/overall timeouts. These are cooperative test guards, not kernel-enforced aggregate limits; no intentional OOM test runs. Native preview workers retain their own 2 GiB limit.

Set `XDG_CACHE_HOME` inside the launched shell: Flatpak replaces an outer `--env=XDG_CACHE_HOME=...` with its application cache directory. The original and improved recorded runs both used that application cache; still-preview temporary files were removed normally. Their JSON/screenshots/scratch projects remain in the explicit output directories. The command above isolates the cache for subsequent runs.

The 16 ms GLib heartbeat measures event-loop scheduling intervals, not FPS or end-to-end input latency. Preview-ready timing includes worker startup/decode/reduction/PNG transfer; first-paint timing uses GTK's `after-paint`, only for a viewer already mapped when the result arrives. Screenshots have a separate measurement phase. The test drives actual controls and app callbacks programmatically; it is not a human usability review. RSS sums may count shared pages twice and miss peaks shorter than 50 ms; they exclude file cache and GPU memory. This probe opens the full-resolution sources but displays at most 1280 pixels per axis; it does not decode every imported photo or export videos. Cache warmth and other desktop activity are uncontrolled. Raw JSON samples, screenshots and the scratch project stay in the local ignored output directory.

For Linux/glibc allocation diagnosis, add `--profile-memory`. It records `tracemalloc` deltas, profiler overhead, glibc used/free heap space and `smaps_rollup` at checkpoints, and compares reset with explicit garbage collection and `malloc_trim(0)`. Screenshots are skipped to exclude capture allocations. Profiling and checkpoint summaries perturb memory/timing; use a separate unprofiled run for performance acceptance. Neither forced collection nor allocator trimming is part of production behavior. The trace includes the benchmark's own growing sample lists, so attribute allocations by source before interpreting growth as an application leak.

### Stage profiling of managed export

`stage-profile.patch` adds wall-clock counters to a **disposable copy** of the native worker. It does not alter production logging or introduce a user preference. Apply and compile from the repository root with the same library selection, optimization and floating-point flags as the production build:

```bash
profile_dir=$(mktemp -d /tmp/ptm-profile.XXXXXX)
patch -o "$profile_dir/renderer.cpp" native/renderer.cpp < benchmarks/engine/stage-profile.patch
c++ -std=c++17 -O3 -ffp-contract=off -pthread -Inative \
  "$profile_dir/renderer.cpp" -o "$profile_dir/timelapse-render" \
  $(pkg-config --cflags --libs libavcodec libavformat libavfilter libavutil libswscale lcms2) -ldl
TIMELAPSE_RENDERER="$profile_dir/timelapse-render" \
  TIMELAPSE_GPU_DIR="$PWD/build-native/native" PYTHONPATH=. \
  python3 benchmarks/engine/native_benchmark.py /absolute/sequence.json "$profile_dir/results" --counts 24
```

For private development libraries, set `PKG_CONFIG_PATH` and the runtime library search path to that same fixture; do not mix host and packaged libraries. The harness runs CPU and CUDA, so CUDA requires real device access. Keep other builds/tests idle while measuring. Counter labels cover packet reading, decoder calls, managed color (packing plus ICC), filter calls, synchronous GPU processing/transfers, encoder calls, mux calls and initial stream probing. `decode_wait` measures the consumer's wait for a parallel preview slot. Counters are synchronized across decoder threads; decode call times overlap each other and processing, so their sum can exceed elapsed time. They are not CPU utilization. Initialization, teardown and runner overhead are not fully attributed; stages need not sum to the whole job.

The initial 24-frame CPU run attributed 10.98 of 11.42 seconds to managed color. The two-thread implementation preserves transform flags and processes disjoint rows of the existing buffers. This is CPU color conversion even when geometry runs on CUDA. See [the color/memory contract](../../docs/COLOR_AND_MEMORY.md) and `color-threading-validation-2026-11-25.json` for before/after data, precision checks and remaining limits.

The refreshed patch also measures Deflicker's RGB48 conversion, exposure gain, raw-cache writes and final output publication (`finish`, including any durability barrier). Session caches skip `fsync`; exported media still requires it. Corrected JPEG preparation can overlap filtering of the previous frame, so these wall-time counters overlap too; do not add them to infer elapsed time. Final performance acceptance uses the uninstrumented installed app.

For the still-preview transport comparison, use `preview_transport_benchmark.py --source /absolute/timelapse_test_images --output /new/results/folder --renderer /absolute/profiled/timelapse-render` in the matching installed runtime, with `TIMELAPSE_RENDERER` pointing to its native worker and `TIMELAPSE_MEMORY_MIB=2048`. Mount the supplied source folder read-only, as in the GUI probe. It compares encoder defaults with PNG compression levels 0, 1 and 3 on six specified frames from the 115-frame fixture. Each variant must decode to exactly the same RGB48 bytes, independently checked with the FFmpeg executable. Only the verifier uses that executable; the application path remains direct-library. The optional stage counters come from the disposable patched worker. The script strips planner encoder options before each variant so the baseline remains valid when production preview settings change. Variant order and filesystem warmth are not randomized; use GUI measurements separately for delivered playback performance.

### Serial ProRes and Deflicker analysis profiling

The historical profiler patches target their recorded renderer source hashes. The bounded-parallelism update changes the shared decoder path; rebase instrumentation before profiling the current renderer. Keep the old patches/evidence intact when reproducing the earlier measurements.

`export-analysis-profile.patch` is the separate diagnostic patch for serial exports and full-source Deflicker analysis. It adds fixed-size elapsed-time/call counters for JPEG decoding, RGB48 conversion, luminance measurement, correction, filters, GPU processing/transfers, encoding and publication. Apply it only to a disposable renderer copy, with the same headers, compiler flags and libraries as its uninstrumented control. It does not replace `stage-profile.patch` or instrument every parallel preview decode path.

The [27 November profile](../../docs/EXPORT_ANALYSIS_PROFILE.md) records an installed/control/instrumented analysis comparison, six 24-frame ProRes calibrations, and full 999-frame CPU/CUDA profiles. Exact native commands, stage counts, source/build hashes and verification results are in [the validation record](export-analysis-profile-validation-2026-11-27.json). Local reproduction scripts and raw reports remain under `build-native-foundation/export-analysis-profile/`. These scripts deliberately refuse existing output paths: use a new campaign directory for another run, preserving the old evidence.

Build the diagnostic and an untouched control sequentially in the matching Flatpak SDK, using `-std=c++17 -O3 -ffp-contract=off -pthread -D_GLIBCXX_ASSERTIONS=1 -D_FILE_OFFSET_BITS=64` and the private FFmpeg/lcms2 libraries. Before interpreting stage timings, run the precision/cache checks against the diagnostic binary, then compare analysis samples/correction files and all encoded packet hashes against the installed worker. The verifier uses FFmpeg executables; rendering remains direct-library. Do not infer quality preservation from matching metadata alone.

Keep the existing read-only input mount, native admission checks, app scope (1,280 MiB soft / 2 GiB hard / zero swap), 1,536 MiB charged-memory stop, aggregate-RSS/host/VRAM/AC guards and 5 GiB free-disk reserve. This campaign uses 360 seconds for analysis, 240 for calibration and 1,800 for the two full exports plus verification; outer deadlines add 60 seconds. No parallel performance workloads, intentional memory-failure tests or cache flushing. Fixed counters do not accumulate per-frame timing records. These are elapsed call times, including waits, not CPU utilization or allocation attribution; serial-stage sums are checked against elapsed native time. They must not be reused as additive timings for overlapped preview processing.

### Bounded encoder and analysis qualification

The [27–28 November update](../../docs/BOUNDED_PARALLELISM.md) compares ProRes ceilings of two/four/six threads in forward and reverse order, repeats 999-frame Deflicker analysis in both orders, then runs fresh baseline CPU, selected CPU and selected CUDA full exports. All packet hashes and analysis samples/curves must match; each full video is decoded separately. The six-thread ceiling is reduced when CPU count or the native memory estimate cannot admit the extra workers. JPEG analysis reuses exactly two decoder slots; other formats retain the serial path.

`tests/test_parallel_processing.py` covers exact serial/parallel sample and curve parity, reference areas, JPEG layouts/profiles, cancellation, malformed/changed images, constrained ProRes fallback and threading-option bypass rejection. Run it with the existing native/Deflicker/preview/GPU suites against the chosen binary in its matching contained runtime. Native test fixtures now use 2 GiB. Continue excluding intentional OOM/forced-stop probes in this local workflow; the report names the compiler-dependent skip explicitly.

[The validation record](bounded-parallelism-validation-2026-11-27.json) retains the production diff, before/after build hashes, exact native commands, guards and installed checks. Raw campaign scripts are in `build-native-foundation/bounded-parallelism/`; their baseline/install references and exclusive output paths belong to this campaign. Prepare a fresh directory and verified current baseline for another run. Preserve the read-only photo mount, native checks, unchanged memory/AC/VRAM/disk safeguards, bounded telemetry and sequential workloads. Do not use the prior preflight/install scripts blindly against a newer installation or overwrite existing evidence. This campaign updates only the local foundation worker, with a separate development bundle, and verifies the installed renderer after installation.

### Prepared native playback

Add `--deflicker --cache-mib 128 --seconds 180` for the corrected-playback eviction check. It uses the 115-photo sequence, source reference rectangle `(64, 864, 230, 400)`, strength 0.6 and a 31-frame window. Analysis and the first cold pass are timed separately; the small diagnostic disk budget forces repeated preparation throughout playback. Reset must remove both playback and exposure-analysis artifacts. This measures cold application caches; the operating-system file cache is not flushed. Retain the read-only source mount and RAM/VRAM/deadline guards below.

`prepared_playback_benchmark.py --source /absolute/timelapse_test_images --output /new/results/folder --seconds 120` exercises the installed app on Wayland with the supplied 115-frame sequence. `--seconds` accepts 10–7200 in multiples of ten, default 60. Use the same read-only source mount and installed test Python as the catalog probe. Set `TIMELAPSE_RENDERER=/app/bin/timelapse-render` and `TIMELAPSE_MEMORY_MIB=2048`. To isolate the cache, set `XDG_CACHE_HOME` **inside the Flatpak shell**; Flatpak rewrites an outer `--env=XDG_CACHE_HOME` setting.

The probe imports the full catalog, prepares the first window, records the first cold pass separately, then measures warmed playback with a 9:16 crop, pauses/resumes without rebuilding, changes clips and resets. It verifies source metadata before/after and cache cleanup, samples GUI/child RSS and disk-cache bytes every 50 ms, and stops above 2 GiB aggregate RSS, below 3 GiB host available memory, or above the cache's disk budget. These are probe safety stops, not a production aggregate memory cap. Keep other builds/tests idle. Record GPU-wide memory separately; it includes other applications.

For a longer soak, use `--long-sequence --seconds 1800`. The overall internal timeout is the requested duration plus 180 seconds; the external process/GPU supervisor must allow that duration too (the recorded 30-minute run uses 2100 seconds). It stops below 512 MiB available global VRAM or after three failed GPU samples, then terminates the process group, escalating only if it cannot stop. A memory-monitor exception also fails the probe instead of continuing unmonitored. No intentional allocation failure or OOM test is part of this workflow.

Telemetry is bounded: frame, RAM, heartbeat and loop records use rings of at most 2048 entries; request/generation maps hold at most four entries each. Lifetime scalar counters retain full-run frame counts, order, loops, peak RAM/disk/swap and maximum paint/loop gaps. Distributions and `samples.json` cover **retained tails only**, with the scope stated in `results.json`; they are not whole-soak percentiles. Runs longer than 180 seconds record minute checkpoints containing last-minute GUI RSS median, aggregate RSS peak, interval fps, file descriptors and thread counts. At most 120 playback checkpoints exist under the two-hour duration cap. The rings fill during the first two minutes, so assess later trends separately from initial allocator/telemetry warm-up. The earlier unlimited-telemetry records remain historical measurements.

Record window visibility and desktop interaction. A memory soak with Alt-Tab/window switching can assess retention through those transitions, but cannot establish uninterrupted foreground frame rate. Keep the test window continuously visible and unobscured for a separate presentation-performance qualification. Report wall-clock duration, delivered frames and observed loops rather than calling a partly interrupted session continuous decoding.

GPU runs also record `memory.current` and selected byte-valued `memory.stat` categories at the initial observation, checkpoints/reset and new sampled-current peaks. One-second history retains at most 2048 entries in `samples.json` → `charged_memory`; one maximum-current snapshot survives tail eviction in `results.json` → `gpu_scope.sampled_peak`. Existing 50 ms safety checks remain. Reads are not atomic, and subcategories overlap: do not sum `shmem`/`file_mapped` into `file` again or present the snapshot as an exact decomposition of the kernel peak. See the [controlled charged-memory investigation](../../docs/CUDA_CHARGED_MEMORY.md) for the cold/warm comparison and limits of attribution.

For an AC-powered soak, pass `--ac-online /sys/class/power_supply/AC/online` to `gpu_assessment_guard.py` (use the actual mains-supply path on the host). It requires `1` before launch and at every supervisor sample; disconnection or an unreadable status stops the child through the existing process-group termination path. The option leaves all memory/VRAM/deadline checks enabled. Use a fresh output directory for each attempt. The [completed two-hour AC soak](../../docs/CUDA_TWO_HOUR_AC_SOAK.md) records bounded retention, a higher charged-memory peak and a late presentation stall.

Frame-ready latency, frame-clock presentation scheduling and GTK `after-paint` delivery are separate metrics. Prefetching advances the request generation before the current frame is drawn, so paint attribution follows the actual presentation method rather than the latest request. `target_met` means at least 23.5 painted fps on average with correct ready-frame order and completed checks; it does **not** guarantee even frame spacing, physical monitor delivery or every ready frame being painted. Inspect paint intervals and memory checkpoints as well. Initial preparation and the first cold pass are excluded from warm throughput and reported separately. `cache_bytes` is the first window's size; `disk_peak_bytes` is the sampled session peak. Capture/raw samples remain in the output directory; the checked-in record identifies source/install hashes. The ordinary fixture qualifies one repeatedly played 115-frame sequence, not every sequence or hours of use.

Add `--long-sequence --seconds 120` to build a disposable 2,600-frame sequence of symlinks to those 115 photos, with a deliberately reduced **128 MiB** cache budget. No originals are copied or changed. It seeks across window boundaries and to frame 2,599, revisits evicted windows, then measures cold playback and reset. This fixture represents over 5 GiB of uncached display frames while forcing eviction with only two windows resident on disk. Inspect frame counts to establish how much of the sequence was decoded; at 24 fps a two-minute run also crosses the loop boundary. These are cold application caches, not flushed operating-system file caches or 2,600 distinct photographs. The diagnostic budget override is confined to the benchmark process; buffering remains possible and `target_met` may be false.

`loop_paint_gaps_ms` records observed last-frame → first-frame paint intervals separately from average throughput. Require at least one observed wrap when qualifying the loop handoff; an empty list does not establish smooth looping. Compare these intervals with ordinary paint jitter and inspect the correct-order result and cache limits. Balanced windows remain at most 24 frames, so a 2,600-frame clip now ends in a 23-frame window instead of an eight-frame tail. The renderer and pixel format are unchanged.

### Full distinct-catalog cache qualification

Run `catalog_playback_benchmark.py --source /absolute/timelapse_test_images --output /new/results/folder` using the installed test Python inside the foundation Flatpak. Mount the source read-only, select `TIMELAPSE_RENDERER=/app/bin/timelapse-render`, and set `TIMELAPSE_MEMORY_MIB=2048`. The script asserts installed-module provenance and uses the same `PlaybackSession` as the GUI, without opening a window. Desktop visibility does not control this consumer.

It checks distinct device/inode identities, then reads every catalog frame sequentially at a paced maximum of 24 reads/second. First/middle/last frames of each sequence are independently prepared through the one-frame serial decode path; cached pixels must match their hashes. Those references are deleted before the session starts. Each session has a 128 MiB diagnostic cache, two window slots and one builder. A full-sequence streaming RGB8 hash, source/display dimensions, read timings, loop-back check, and post-close RSS/fd/thread counts are recorded. Loop-back reads can launch prefetch work, which is cancelled and joined at close.

The 50 ms monitor stops above 2 GiB summed parent/descendant RSS, below 3 GiB host available RAM, above 128 MiB cached pixel files, on monitoring failure, or after 1200 seconds. Memory samples and per-sequence latency samples retain at most 2048 entries; scalar peaks cover the full run. The recorded supervisor also monitors global VRAM and imposes a 1260-second outer timeout. These are diagnostic safeguards, not a strict production aggregate-memory cap. No intentional OOM probe is needed.

Timing covers a paced cache consumer, including hashing and sleep overhead, not GTK painting or a maximum-throughput decoder benchmark. Preparation/reference/cleanup time is reported separately from paced reads. Keep other benchmark jobs idle; OS file-cache warmth is uncontrolled. This expands source coverage, but does not qualify all formats, secondary images in multi-picture files, calibrated display color or exports.

### Parallel JPEG decode comparison

Preserve the previous serial native executable before rebuilding, then run:

```bash
PYTHONPATH=. python3 benchmarks/engine/decode_pipeline_benchmark.py \
  --source /absolute/timelapse_test_images --output /new/results/folder \
  --baseline /absolute/serial/timelapse-render --candidate /absolute/new/timelapse-render
```

Both workers must use the same private FFmpeg libraries. The harness compares five windows covering all 115 full-resolution fixture photos, then the full sequence. Complete cache files must have identical SHA-256 hashes. It samples worker and aggregate RSS during rendering, stops above 2 GiB aggregate or below 3 GiB available host memory, and performs streaming file verification after measurement before removing scratch pixels. The baseline always runs first; file-cache warmth and run order are not randomized. Use the installed GUI probe separately to assess delivered playback, disk eviction and responsiveness.

### User-cgroup qualification

Run `PTM_TEST_CGROUP=1 python3 -m pytest -q tests/test_memory_scope.py tests/test_native.py` on the native host with a systemd user session and cgroup-v2 memory controller. Explicit NVIDIA/HIP test selection also enables these checks. The unsanitized memory probe must be built; its absence is a failure in this opt-in qualification. Ordinary Flatpak CPU suites skip real host-controller tests and exercise unsupported-launch/direct-worker refusal instead. Tests use disposable user scopes, including a 128 MiB kernel OOM, and require no sudo or system-wide configuration changes.

`native_benchmark.py` now samples GPU-job `memory.peak` and `memory.events` after rendering begins. These are observations while the scope is alive, not guaranteed final counters. Successful GPU jobs also log the effective limit verified inside the worker. Accounted cgroup memory can be lower than RSS because of page ownership and driver accounting; do not label these numbers total GPU host-memory consumption. See `cgroup-validation-2026-11-25.json` and the current memory contract.


### Native Timing preview qualification

`timing-preview-validation-2026-11-26.json` records the shared existing-Timing map and GUI migration. Reuse the guarded `prepared_playback_benchmark.py` launch described above with `--seconds 30 --timing-speed 0.5` and a fresh output directory. `--timing-speed` accepts 0.5, 1 or 2; it selects Timing, applies that constant speed, checks presented source paths against output-frame indices and uses a 128 MiB diagnostic source cache. Run only one real-photo benchmark at a time with the existing RAM/VRAM/deadline guards and read-only source mount. The measured half-speed run uses the 115-frame original clip, not the repeated long-sequence fixture.

The 35 frame-selection regression cases in `tests/test_native.py` compare the shared map with exact RGB16 native and CLI output. `tests/test_workspace.py::test_native_timing_playback_seek_edit_and_reopen` checks the installed GUI transport, lifecycle and document persistence. Keep both intentional memory-stop test names deselected when running the application suite. This short run does not replace the longer cache/GUI soak qualifications or establish 2× cold-decode throughput.


### Per-sequence Trim/Hold qualification

`trim-validation-2026-11-26.json` records version-4 timing persistence, the approved Trim UI and trimmed-domain native caching. The installed suite passes 339 tests, with intentional memory-stop cases excluded. `test_trim_hold_pixels_and_excluded_sources` compares native/CLI RGB16 output against the map while corrupting excluded files; `test_empty_filter_output_preserves_existing_file` verifies failure before atomic replacement. The guarded local `build-native-foundation/run-trim-qualification-final.py` invokes `trim-qualification-final.py` using the original photos read-only, a 128 MiB cache, RAM/VRAM guards and a short playback deadline. Use a fresh artifact directory for another run. The record links the exact screenshot, source/install hashes and test logs. The playback result is a ten-second check, not a longer-session qualification.

### Export workflow regression

Run `prepared_playback_benchmark.py --source /absolute/timelapse_test_images --output /new/gui-results --seconds 10 --deflicker --cache-mib 128 --export-workflow` in the matching Wayland runtime with the existing guards and read-only source mount. The historical `--concurrent-exports` spelling remains an alias for saved launchers; the current scenario tests **sequential export**, not simultaneous playback/rendering. `concurrent_workload.py` retains its historical filename; current reports use `export_workflow` and `policy=export-is-final-step`.

The scenario starts playback, requests export, and asserts that playback stops and Play is disabled immediately. Preparation cancellation must start no renderer. CPU/CUDA jobs must wait for preview cleanup, save the project during encoding, preserve output on active cancellation, re-enable Play on completion/cancellation, and stay paused until Play is explicitly requested. The existing bounded telemetry, shutdown checks and native limits remain unchanged. The ten-second option is the final playback interval, not the full scenario duration.

`verify_concurrent_workload.py /absolute/gui-results /new/verification-results` supports both historical and current report keys and compares against fresh isolated native renders. When the renderer, settings and source inventory are unchanged, the [final-step campaign](../../docs/EXPORT_WORKFLOW.md) instead compares complete packet digests, correction curves and preview samples against the prior verified baseline and fully decodes both new exports; it does not repeat identical reference renders.

The [earlier concurrent workload](../../docs/CONCURRENT_WORKLOADS.md) and [manual-pause experiment](../../docs/PREVIEW_ADMISSION.md) are historical evidence. Their proposed simultaneous-playback/export goals were withdrawn by the user. Optimize each stage independently. Frame readiness can repeat across deliberate cancellation of an unpresented frame; use displayed-frame order for this lifecycle test. Aggregate fps includes intentional export pauses and is not a steady-playback target.
