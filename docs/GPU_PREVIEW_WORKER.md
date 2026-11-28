# Reusable GPU preview worker — 26 November 2026

**Follow-up:** [Flatpak CUDA qualification](FLATPAK_GPU.md) now covers the local installed candidate and actual Wayland presentation. The host measurements below remain historical evidence.

The host development path now reuses one native GPU worker across the existing bounded cache windows. A two-minute corrected real-photo test delivered **24.00 fps** through 25 loops while repeatedly evicting and rebuilding the cache. This qualifies **headless cache delivery**, not GTK/Wayland presentation or the installed Flatpak. The default remains CPU.

## What changed

`PreviewWorkerRunner` uses the existing native runner's private temporary directories, cancellation escalation and systemd memory scope. `PlaybackSession` owns the persistent worker, uses it for initial preparation and subsequent windows, and reaps it on session close. Normal sequential playback retains the same PID. A distant seek can cancel an irrelevant pending window, reap the old worker and start a fresh one. Failed jobs terminate the worker; no poisoned GPU context is reused.

The native worker keeps only the GPU module/context, geometry-dependent device buffers and resampling tables between jobs. Source decoders, color/filter graphs, output buffers and files still close at each window boundary. The shared CPU exposure formula now supplies the canonical 16-bit GPU lookup directly; the earlier assessment's synthetic-ramp adapter is no longer needed. The lookup remains a fixed 128 KiB per prepared frame/device. CPU correction and normal CPU playback remain available.

The worker accepts only one cache request at a time, with at most 24 source frames. Backend, module directory, RAM limit and VRAM limit are fixed for its lifetime. Geometry changes free the old device buffers before creating new ones. Idle workers retain their context until cancellation/session close; they do not hold decoded sequences in RAM. A request failure or malformed protocol ends the process. This is an internal preview transport, not a general command server or a network endpoint.

The binary request is a four-byte little-endian payload length followed by NUL-terminated argv elements, excluding the executable. Payloads are capped at 64 KiB and 127 elements; empty values and incomplete/truncated requests are rejected. Startup emits `worker_ready=1`; frame progress retains the existing format, and each completed request emits `worker_result=<code>` after atomic publication. Clean stdin EOF releases the device. The parent always waits for a stopped writer before removing temporary files.

## Real-photo qualification

Fixture: 115 original 4592 × 2584 JPEGs, 1280 × 720 display cache, Deflicker strength 0.6, window 31, source region `(64,864,230,400)`. Hardware: Quadro RTX 3000, 6 GiB VRAM. The 128 MiB diagnostic disk cap forces two balanced 23-frame windows; the production cache limit is unchanged.

| Measurement | Result |
|---|---:|
| Timed consumption | 2,881 frames / 120.013 seconds |
| Cadence between first and last consumed frames | 24.000 fps |
| Completed loops | 25 |
| Worker PIDs during timed playback | 1 |
| Initial analysis | 6.762 seconds |
| Initial cache window, including worker launch | 1.094 seconds |
| Worst timed frame read | 25.11 ms |
| 99th percentile timed frame read | 20.18 ms |
| Aggregate process RSS peak | 573.32 MiB |
| Worker cgroup charged-memory peak | 446.31 MiB |
| Playback disk peak | 121.29 MiB |
| Distant uncached seek checks | 1.130–1.165 seconds |

The benchmark consumes frames at 24 fps, hashes each frame and checks its identity on every subsequent loop. It exercises the actual `PlaybackSession` builder/prefetch/eviction path. It does not create GTK textures or measure physical presentation. The earlier 21.44 fps short-job assessment included recreating the GPU worker for each job; these are different workloads, not directly interchangeable GUI frame-rate results.

Aggregate RSS medians across successive 30-second intervals were 552.45, 567.45, 568.96 and 568.99 MiB: allocator warmup settles during this short run. The benchmark supervisor and the GPU worker occupy separate verified user scopes; their charged-memory peaks must not be mislabeled as one aggregate cgroup total. Aggregate RSS sampling includes descendants across those scopes.

The worker's scope enforces a 2 GiB memory limit, zero swap and group-wide OOM handling. Its native RSS watchdog stays alive between requests. The supervisor retains the 2 GiB aggregate RSS stop, 3 GiB available-host-memory reserve, 512 MiB free global-VRAM reserve, fail-closed monitoring and deadline. There were no scope limit/OOM events, swap or guard stops. GPU-wide usage ranged from 1,196 to 1,397 MiB; these numbers include unrelated desktop applications. The original 11,023-file inventory was unchanged, and caches/analysis and workers were cleaned up after the test. No intentional memory-stop/OOM tests ran.

## Tests and remaining gates

- **55 hardware/worker checks pass**, including CUDA precision, repeated-job parity, context rebuild, overlapping-request rejection, busy/idle cancellation, callback failure, clean EOF, malformed/oversized requests, fixed resource configuration, source failure, eviction/seek cleanup, Flatpak refusal and three existing still-preview validation cases.
- **309 core regression checks pass**, with eight skips and four prohibited memory-stop cases deselected. A separate startup check verifies that an incompatible worker handshake is terminated and reaped.
- **60 focused ASAN/LSAN checks pass**; six real-GPU cases are skipped in that sanitizer run. Private FFmpeg and GPU driver/device code are not sanitizer-instrumented.
- **38 host application/worker checks pass** with 18 skips, including GUI/runtime and GPU opt-in cases. This does not qualify the actual GUI on the host.
- Existing independent GPU tests retain exact identity/crop and full-range corrected CPU/GPU output agreement; resized output is within one 16-bit level of the float64 Lanczos reference. GPU and FFmpeg resizing are not asserted to be byte-identical.

Flatpak GPU containment/driver packaging and actual cold/evicted GTK/Wayland presentation are the next gates. AMD execution, longer retention/idle sessions, device failure under real load, other camera/profile/storage combinations, HDR and non-Linux platforms remain open. Distant seeks can still require a fresh context and roughly one second of preparation. This implementation does not enable automatic GPU fallback: an explicitly selected unavailable backend reports an error; the normal CPU path remains the default.

## Host development use

Use the freshly built native renderer and its matching GPU modules. `TIMELAPSE_PREVIEW_BACKEND=cuda` selects reusable CUDA preview; `hip` is implemented but hardware-unqualified. `cpu` or an unset variable preserves ordinary CPU playback. This preview selector is separate from the existing export backend setting. Flatpak admits GPU startup only with verified app-scope containment; see the follow-up for setup.

Reproduce the measured test with a **fresh** output directory:

```sh
systemd-run --user --scope --quiet --collect --no-ask-password --expand-environment=no \
  --property=MemoryMax=2147483648 --property=MemorySwapMax=0 --property=OOMPolicy=kill -- \
  env PYTHONPATH=. OPENBLAS_NUM_THREADS=1 TIMELAPSE_PREVIEW_BACKEND=cuda \
  TIMELAPSE_MEMORY_MIB=2048 TIMELAPSE_GPU_DIR="$PWD/build-native/native" \
  TIMELAPSE_RENDERER="$PWD/build-native/native/timelapse-render" \
  python benchmarks/engine/gpu_assessment_guard.py \
  --report build-native-foundation/gpu-worker-repeat-guard.json --seconds 240 -- \
  python benchmarks/engine/gpu_worker_benchmark.py \
  --source /home/carlosm/Documents/Dev/Py-Timelapse-Maker/timelapse_test_images \
  --output build-native-foundation/gpu-worker-repeat --seconds 120
```

See [machine-readable evidence](../benchmarks/engine/gpu-worker-validation-2026-11-26.json). The installed foundation Flatpak was not updated; no push or release was made.
