# GPU Deflicker assessment — 26 November 2026

**Historical assessment.** The [reusable worker implementation](GPU_PREVIEW_WORKER.md) supersedes the next-step recommendation below. The patch and measured hashes describe the earlier source state; do not apply that patch to the current renderer. Use the current worker document and [Flatpak qualification](FLATPAK_GPU.md) for reproduction.

The host CUDA prototype has enough sustained processing throughput for 24 fps, but **the current short-window lifecycle and installed GUI are not qualified at 24 fps**. Keep the CPU default. Next, reuse one contained GPU worker/context across bounded cache windows; then qualify Flatpak packaging, containment, cancellation and actual presentation. Do not increase RAM buffering to hide startup costs.

## Measured result

Original sources: 115 JPEGs at 4592 × 2584; output: 1280 × 720. Deflicker uses source region `(64,864,230,400)`, strength 0.6 and window 31. Hardware: Quadro RTX 3000, 6 GiB VRAM. Runs alternate CPU/GPU ordering and include decoding, color conversion, lookup construction, host/device transfers, correction, resizing, display-cache writes, context setup and teardown.

| Host worker workload | CPU | CUDA |
|---|---:|---:|
| 3 passes, windows of 24/24/24/24/19 frames, 345 frames per backend | 19.70 fps | 21.44 fps |
| Same short windows, after the first completed frame | 24.74 fps | 35.20 fps |
| 12 passes, 115-frame streams, 1,380 frames per backend | 21.19 fps | 30.12 fps |
| Same streams, after the first completed frame | 22.18 fps | 34.39 fps |

The longer comparison ran for 119.80 seconds including analysis and monitoring; every CUDA stream exceeded 28 fps including startup. These are host cache-production rates, **not GTK frame-presentation measurements**. New-worker/context/cache timing is cold; the operating system's source-photo cache was not flushed. Desktop activity and CPU clocks are uncontrolled; short-window and longer-run CPU figures must not be combined as a single baseline. The app uses balanced windows of at most 24 frames; its window sizing is unchanged.

Short windows remain below target because per-job startup and teardown consume the GPU processing advantage. The 115-frame diagnostic amortizes those costs without retaining 115 decoded images: it uses the same two JPEG decoder slots and one prepared-frame overlap. It writes one disposable 303.22 MiB cache under a 384 MiB diagnostic cap, then deletes it. This larger *disk* artifact is assessment-only; the GUI's cache policy was not changed. Short-window diagnostics use a 128 MiB disk cap.

## Implementation and quality

The CUDA and HIP modules expose an additional `ptm_gpu_process_exposure` entry point. It uploads packed RGB48BE once, applies the existing canonical 65,536-entry exposure lookup inside the horizontal Lanczos-3 pass, then uses the existing vertical pass and planar 16-bit output. Correction occurs before resizing. There is no full-resolution CPU planar repack or CPU correction walk. The extra lookup costs a fixed 128 KiB of device memory, included in admission accounting; it is allocated lazily and freed with the device. Existing planar resize callers remain supported. The assessment adapter fixes GPU selection before asynchronous preparation so it never reads mutable backend state from that thread.

The production renderer and installed application are unchanged. A [disposable renderer patch](../benchmarks/engine/gpu-deflicker-renderer.patch) exercises the new operation under the existing native cgroup and resource checks. It derives the lookup by applying the existing CPU exposure routine to a fixed 256 × 256 value ramp, so the assessment does not introduce a second exposure formula. Explicit CUDA/HIP selection is required; this adapter is not an automatic-fallback implementation or production integration.

**79 selected tests pass**: 29 hardware GPU/assessment checks and 50 CPU Deflicker/portable checks. Validation checks the full 16-bit range, channel order, crop, up/downscaling, padded rows, repeated use and invalid stride/budget/geometry rejection. Fused correction/resize is byte-identical to CPU lookup followed by the existing GPU resize. Resampled values remain within one 16-bit level of an independent float64 Lanczos-3 reference; identity and crop are exact. Full-worker TIFF → corrected PNG identity checks cover every 16-bit value at −1, 0 and +1 EV and require exact CPU/GPU agreement.

GPU Lanczos and FFmpeg Lanczos are not asserted to be byte-identical. Across the first 24 real-photo display frames, maximum difference was **one 8-bit display level**, mean absolute difference **0.01697 levels**, and no component differed by more than one level. This is a measured precision result, not artistic or calibrated-display acceptance. No precision reduction, reduced-resolution decode or weaker resize filter was used. Display caches still use the existing 8-bit display format after 16-bit processing.

## Memory and containment

Every hardware test runs in a verified cgroup-v2 user scope with `memory.max=2147483648`, `memory.swap.max=0` and `memory.oom.group=1`. The supervisor also stops on aggregate RSS above 2 GiB, host available memory below 3 GiB, global free VRAM below 512 MiB, monitor failure or deadline. Native worker limits remain in place, including a 1 GiB GPU buffer budget and 128 MiB VRAM admission reserve. No intentional OOM or memory-stop probe runs.

- Short-window comparison: 598.23 MiB sampled aggregate RSS peak; 441.84 MiB cgroup charged-memory peak.
- Longer comparison: 558.46 MiB sampled aggregate RSS peak; 937.61 MiB cgroup peak including the larger disposable file cache. Aggregate RSS peaks in successive 30-second intervals were 558.46, 556.31, 555.91 and 555.90 MiB.
- No swap, cgroup limit/OOM events or guard stops. Minimum available host memory in the longer run was 12,131.04 MiB.
- GPU-wide usage ranged from 1,196 to 1,397 MiB of 6,144 MiB. These totals include unrelated desktop applications and are not per-worker allocation measurements.
- The original 11,023-file, 43,962,287,616-byte photo inventory was unchanged after both comparisons. Temporary cache files were removed after each run.

A two-minute repeated-worker check does not establish multi-hour stability or memory retention inside a future persistent worker.

## Reproduce and continue

Build named GPU targets only; do not run the intentional memory-stop Meson tests:

```sh
CCACHE_DIR=/tmp/ptm-ccache NVCC_CCBIN=/usr/lib64/rocm/llvm/bin/clang++ \
  meson compile -C build-native timelapse-cuda timelapse-kernels timelapse-hip
mkdir -p build-native-foundation/gpu-assessment
cp native/renderer.cpp build-native-foundation/gpu-assessment/renderer.cpp
patch build-native-foundation/gpu-assessment/renderer.cpp < benchmarks/engine/gpu-deflicker-renderer.patch
c++ -std=c++17 -O3 -pthread -ffp-contract=off -Wall -Inative \
  -Ibuild-native/sdk/include/ffmpeg -Ibuild-native/sdk/include \
  build-native-foundation/gpu-assessment/renderer.cpp \
  -o build-native-foundation/gpu-assessment/timelapse-render \
  -Lbuild-native/sdk/lib -Wl,-rpath,"$PWD/build-native/sdk/lib" -Wl,--disable-new-dtags \
  -lavcodec -lavformat -lavfilter -lavutil -lswscale -llcms2 -ldl
```

Run the benchmark with a fresh output folder and the safeguards active:

```sh
systemd-run --user --scope --quiet --collect --no-ask-password --expand-environment=no \
  --property=MemoryMax=2147483648 --property=MemorySwapMax=0 --property=OOMPolicy=kill -- \
  env PYTHONPATH=. OPENBLAS_NUM_THREADS=1 \
  python benchmarks/engine/gpu_assessment_guard.py \
  --report build-native-foundation/gpu-assessment/guard.json --seconds 240 -- \
  python benchmarks/engine/gpu_deflicker_benchmark.py \
  --source /home/carlosm/Documents/Dev/Py-Timelapse-Maker/timelapse_test_images \
  --renderer build-native-foundation/gpu-assessment/timelapse-render \
  --gpu-dir build-native/native --output build-native-foundation/gpu-assessment/photos --passes 3
```

The longer diagnostic uses `--window 115 --passes 12`, a different fresh output folder and a separate guard report. Precision/integration tests use the same guarded scope with `PTM_TEST_GPU=cuda`, `PTM_GPU_ASSESSMENT_RENDERER` pointing to the assessment executable, and `python -m pytest -q tests/test_gpu.py tests/test_deflicker.py tests/test_portable.py`. Keep the prohibited memory-stop cases excluded if broadening the selection.

Before enabling GPU preview: keep a single contained worker alive across bounded windows, preserve latest-request cancellation and CPU fallback, qualify geometry/profile/sequence changes and device failure, implement enforceable Flatpak GPU containment and driver packaging, then repeat cold/evicted GUI playback and longer retention tests. HIP compilation succeeds for the configured gfx1100 target; execution, precision and performance on AMD await hardware. HDR, broader camera/profile samples and Windows/macOS remain unqualified.

See [machine-readable evidence](../benchmarks/engine/deflicker-gpu-validation-2026-11-26.json) for test counts, hashes and full local artifact paths. No installed-app update, push or release is part of this assessment.
