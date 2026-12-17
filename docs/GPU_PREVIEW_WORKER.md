# Reusable GPU preview worker — 26 November 2026

**17 December:** the same worker also serves plain still previews on the CPU backend; see [Still previews](#still-previews-17-december-2026) below.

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

## Still previews (17 December 2026)

The worker also accepts plain still previews (`--still-preview 1`, `--frames 1`, no `--preview-cache`); Pan & Zoom,
geometry and Denoise stay refused in worker mode, so those stills keep one process each. `runner.StillRunner` sends
the viewer still and thumbnails (`app._load_still`) to one app-wide CPU worker (`PreviewWorkerRunner('cpu')`) under the
existing `DECODE_LOCK`. Cancelling the still the worker is rendering stops that worker, as a one-shot still would stop,
so a superseded still never delays the next one; the next still starts a fresh worker. An idle worker survives cancels.
The worker is replaced after a failed request or a configuration change, closed after 20 s idle, at window close and
at exit; if it cannot start, the still runs as its own process. `TIMELAPSE_STILL_WORKER=0` forces one process per
still. The renderer keeps one VA-API device open for its lifetime (`HwDecode`), and prints `worker_log_end=<code>` on
stderr before each `worker_result` so the client has the whole log (`source_size=`) before returning.

Guarded measurement (`qualification/test_still_worker_live.py`, `still-worker.json`; 12 real 4592 × 2584 photos, output
byte-identical to one-shot stills):

| Still | One process each | Worker |
|---|---:|---:|
| VA-API decode, 1/4 | 88 ms | 68 ms |
| VA-API decode, 1/2 | 108 ms | 85 ms |
| CPU decode, 1/4 | 92 ms | 78 ms |
| CPU decode, 1/2 | 123 ms | 118 ms |

These times are the renderer's only. The app then read the 16-bit PNG with GdkPixbuf, which took another 31–39 ms.

### 8-bit display frames instead of PNG

GdkPixbuf shows 8 bits, so the app's viewer stills now ask for one 8-bit playback-cache frame
(`still_preview_command(..., display=True)`, renderer `--encoder ptm-display`, read by `playback.read_still`). That
drops the PNG encode in the renderer and the PNG decode in the app. The full source size comes from the frame header
instead of the log. PNG stays the format for the CLI/MCP `frame_inspect`, Stabilize and Deflicker references.

Display stills use the playback cache's conversion (the high byte of each RGB48 sample), so a still and a playback
frame of the same photo are now identical. 8-bit sources reach RGB48 as `v << 8`, which this returns exactly; rounding
to the nearest of 65535 levels was tried and shifted flat 8-bit colours down a level. GdkPixbuf's PNG loader differs from
both by one level on about a quarter of samples (`qualification/test_png_truth.py`, `png-truth.json`), so the old
PNG stills and playback frames could differ by a level; now they cannot.

Guarded measurement through the shared worker with VA-API (`qualification/test_still_profile.py`, `still-profile.json`;
12 real photos, render plus the app's read):

| Still | PNG | Display frame |
|---|---:|---:|
| 1/4 decode | 49.8 + 34.4 = 84 ms | 37.1 + 0.9 = 38 ms |
| 1/2 decode | 66.6 + 31.8 = 98 ms | 54.7 + 0.8 = 55 ms |

An earlier run of the same test measured 101 → 48 ms and 110 → 64 ms; the saving (45–55 ms) holds between runs.
