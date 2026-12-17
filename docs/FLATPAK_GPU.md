# Flatpak CUDA preview qualification — 26 November 2026

**Full-hour follow-up:** the [unprofiled CUDA soak](CUDA_HOUR_SOAK.md) completes 60 minutes at 23.9965 fps and records a small early memory step followed by a long plateau. The earlier measurements below remain historical evidence.

**Diagnostic follow-up:** [Twenty-minute CUDA retention investigation](CUDA_RETENTION.md) adds allocator measurements and a longer guarded run. It preserves the earlier unprofiled results below as the performance baseline.

The local `foundation` Flatpak now includes an optional CUDA preview module and verifies kernel memory containment before GPU startup. CPU remains the default. This is a development candidate, not a release or AMD qualification.

**Longer follow-up:** the [ten-minute CUDA soak](CUDA_PLAYBACK_SOAK.md) sustains 23.995 fps with the same package and safeguards. It records the longer memory trace and a small late GUI allocation; the two-minute measurements below remain the original qualification.

## Containment

The manifest exposes `/sys/fs/cgroup` read-only. Python checks the current Flatpak scope's memory limit, swap limit and group-OOM setting; the native worker independently verifies that these values come from the kernel cgroup2 filesystem before initializing the device. Missing or unsuitable limits reject GPU startup. No host-command execution or systemd D-Bus permission is granted to the application. Since 16 December 2026, Preferences → Performance can write a proportional version of the drop-in below for users who have none (`MemoryMax=50%`, after confirmation, never overwriting an existing file); see [EDIT_PERFORMANCE_PLAN.md](EDIT_PERFORMANCE_PLAN.md) §8, phase 4.

The host's app-specific systemd configuration caps the **whole application scope**, including the GUI and native children, at 2 GiB with zero swap and group-wide OOM handling. This limit also applies to CPU runs and to other installed branches of the same app ID. It is deliberately a local qualification policy, not an automatically installed package setting. The GUI diagnostics stop at 1.5 GiB charged memory, below that hard ceiling. The [27 November cold-start follow-up](CUDA_SOFT_RECLAIM.md) adds `MemoryHigh=1342177280` (1.25 GiB) to start soft reclaim earlier; this does not change the hard cap or early stop. The [one-hour cold-copy check](CUDA_TELEMETRY_HOUR.md) passes containment and shows GUI growth largely leveling off after diagnostic history fills. Presentation dips remain separate from the memory result; larger exports, AMD and longer durations remain qualification work under this policy. Existing worker RSS/data limits, device allocation accounting, one builder and bounded cache windows remain in place.

[Flatpak documents app-specific scope drop-ins](https://docs.flatpak.org/en/latest/tips-and-tricks.html#configuring-resource-limits-for-apps). For this candidate, close existing instances and install the supplied configuration without overwriting a different existing file:

```sh
scope_dir="$HOME/.config/systemd/user/app-flatpak-io.github.reelmesh.PyTimelapseMaker-.scope.d"
mkdir -p "$scope_dir"
(set -C; cat packaging/flatpak-memory.conf > "$scope_dir/50-memory.conf")
systemctl --user daemon-reload
```

The configuration is installed on the qualification machine. Fresh instances were verified to expose `memory.high=1342177280`, `memory.max=2147483648`, `memory.swap.max=0`, `memory.oom.group=1` and a read-only cgroup mount. To undo this local policy, close the app, remove only this `50-memory.conf` file and run `systemctl --user daemon-reload`. GPU startup will then be refused unless another effective qualifying limit exists. Other applications' limits are unchanged. To roll back only soft reclaim while preserving GPU containment, close the app, remove only the `MemoryHigh` line from `50-memory.conf`, and reload the user manager. Existing files should be reviewed and updated deliberately; the no-clobber setup command above is for first installation.

## Optional local CUDA build

First build the ordinary manifest with `--disable-tests`; do not run intentional memory-stop probes on this machine:

```sh
flatpak-builder --user --disable-tests --disable-rofiles-fuse --force-clean --jobs=2 \
  --state-dir=build-native-foundation/flatpak-state \
  build-native-foundation/app io.github.reelmesh.PyTimelapseMaker.yml
NVCC_CCBIN=/usr/lib64/rocm/llvm/bin/clang++ packaging/build-flatpak-cuda.sh
```

The helper uses the installed CUDA compiler/header as temporary build inputs, compiles PTX for `compute_75`, and builds the small C++ module inside the Flatpak SDK. It links the runtime NVIDIA extension's `libcuda.so.1`; no driver, CUDA compiler or CUDA header is bundled. PTX and our shared module are installed under `/app/lib/timelapse-maker`. This machine used nvcc 13.2.51 and `cuda-cudart-devel-13.2.51-1.fc44.x86_64`; the compiler override above is machine-specific. Module, PTX and header hashes are recorded in the evidence. The standard manifest/CI remains CPU-only; a portable, pinned CUDA build pipeline and broader driver coverage are still required before release. HIP packaging/execution awaits AMD hardware.

Export/install the `foundation` candidate using the commands in [Packaging](PACKAGING.md#installed-wayland-check), after the optional CUDA step. The tested installed commit is `b2da15689e80c29c909822734f468bec5a279346688e00ff1e3b2bc7f041a06d`. The older tracked release bundle is untouched. Explicitly opt into preview with:

```sh
flatpak run --user --env=TIMELAPSE_PREVIEW_BACKEND=cuda \
  --env=TIMELAPSE_MEMORY_MIB=2048 io.github.reelmesh.PyTimelapseMaker//foundation
```

Unset the backend or select `cpu` for ordinary CPU preview. Explicit CUDA failure reports an error; automatic GPU fallback is not implemented. Export backend selection is separate.

## Qualification

The installed runtime passes **507 regression tests** (51 skips, seven deselections), plus **62 selected CUDA, worker-lifecycle and admission checks**. These suites overlap. Nine pure admission cases cover valid, missing, unlimited, invalid and excessive limits, swap, OOM grouping and membership. The GPU suite checks full-range 16-bit correction, independent resize precision, repeated jobs, geometry changes, protocol and cancellation. No pixel-processing algorithm changed in this packaging slice. Prior sanitizer evidence is retained; sanitizers were not repeated for these containment changes.

Regression tests use the checkout's Python with the packaged renderer/runtime. The GUI benchmark imports the installed application from `/app`; all 33 recorded installed files match the build, and every installed Python module matches the checkout. FFmpeg and private GTK hashes are unchanged from the preceding package. Intentional kernel-OOM, watchdog and forced-stop probes remain excluded:

```sh
-k 'not worker_kernel_limits_and_rss_watchdog and not memory_watchdog_failure_cleans_partial_output and not kernel_oom and not scoped_forced_stop'
```

Playback uses 115 original 4592 × 2584 JPEG primary images, full-resolution 16-bit correction, Lanczos resizing to 1280 × 720 and the existing RGB8 display cache. Deflicker strength is 0.6, window 31, reference region `(64,864,230,400)`. A 128 MiB diagnostic cache forces repeated eviction/reconstruction; the production disk policy is unchanged. One GPU worker/context stays alive during sequential playback. Original photos are mounted read-only, and the complete 11,023-file metadata inventory is compared before/after.

The initial 30-second foreground run delivered 23.99 fps with correct order and six loops. The three-minute run completed safely but lost focus for 43.11 seconds and averaged 18.29 fps; it is retained as mixed-visibility memory evidence, not a sustained-24-fps result. Its guard reports return code zero, no stop and unchanged events; an external tool-session status of 143 was also observed and is not used as benchmark success evidence.

The user-coordinated **120.08-second foreground repeat delivered 23.99 fps**, 2,881 painted frames and 25 loops, with no focus loss and correct frame order. Initial analysis took 6.88 s; the first cache window took 1.01 s. One sequential CUDA worker was retained. Loop gaps ranged from 23.18 to 51.56 ms; worst paint gap was 72.97 ms, so cadence is still uneven despite meeting average throughput. Retained-tail paint p95/p99 were 53.90/63.55 ms.

Peak aggregate process RSS was **765.01 MiB**; actual app-scope charged memory peaked at **639.18 MiB** under the 2 GiB limit. These are different accounting measures. GUI RSS was 264.88 MiB at 10 s and 266.18 MiB at 120 s; after reset it was 271.54 MiB with the worker gone. This is a short bounded run, not proof of leak-free multi-hour operation. Disk peaked at **121.29 MiB** under the 128 MiB diagnostic cap. There was no swap, memory-limit/OOM event or guard stop. Both the foreground launch and child guard returned zero. The final Deflicker screenshot was inspected; graph, image and controls render correctly.

The outer supervisor separately enforces host available memory >=3 GiB, global free VRAM >=512 MiB, an aggregate RSS stop, no swap and a deadline. Its cgroup excludes the separately created Flatpak scope: use the benchmark's `gpu_scope.peak_mib` for app charged memory, not the supervisor's smaller peak. Global GPU usage includes the desktop and is not a per-worker allocation measurement. Original inventories, pause/resume, clip-change/reset and cache/analysis cleanup pass in completed runs. No intentional OOM or memory-stop test was run.

Machine-readable [evidence](../benchmarks/engine/flatpak-gpu-validation-2026-11-26.json) retains reports, hashes, guard summaries and artifact paths. Focus state does not prove an unobscured display, and GTK paint callbacks are not physical display scanout measurements. Source filesystem cache was not flushed. Multi-hour CUDA retention, actual AMD execution, broader camera/profile/storage samples, device failure under load, HDR, calibrated display and non-Linux platforms remain unqualified. No push or release was made.
