# Two-hour CUDA soak attempt — 26 November 2026

**Follow-up:** the [27 November AC-powered repeat](CUDA_TWO_HOUR_AC_SOAK.md) completed the full two hours. The incomplete battery attempt below remains historical evidence.

**Incomplete: stopped on battery after 60 completed playback minutes.** The intended 7,200-second run reached 63,365 painted frames and 550 loops at its last minute checkpoint. The supervisor elapsed time, including preparation and shutdown, was 3,642.35 seconds. The earlier [successful full-hour run](CUDA_HOUR_SOAK.md) remains the completed performance qualification; this attempt does not extend it to two hours.

AC was disconnected throughout the observed run. Battery charge began at 93%. A manual stop at 20% was announced, but the next observation after 21% was 16%; SIGINT was sent immediately then. There was no automatic battery watchdog. The benchmark exited 130 following the deliberate interrupt, with no supervisor guard stop. For the repeat, verify AC before launching and stop if it disconnects; do not rely on conversational polling to enforce an exact battery threshold.

## Observed memory and performance

| Measurement | Result |
|---|---:|
| GUI minute-median RSS, minutes 10–60 | 267.059–267.551 MiB |
| GUI minute-median change, minute 10 to 60 | +0.492 MiB |
| App-scope charged-memory peak at interrupt | 743.383 MiB |
| Largest logged minute GUI-plus-children RSS peak | 779.922 MiB |
| Supervisor-plus-descendants sampled RSS peak | 805.723 MiB |
| Minimum sampled available host memory | 12,681.789 MiB |
| GPU-wide used memory | 1,196–1,399 MiB of 6,144 MiB |
| First / last minute painted fps | 20.748 / 13.415 |
| Playback file descriptors / threads | 77–78 / 28–29 |

Memory remained bounded over the observed hour. This is not proof against slower growth beyond that duration. All 60 playback checkpoints were active, and the final checkpoint recorded zero unfocused paints. GPU observations showed memory clocks at 810 MHz and active software power/thermal slowdown flags; the later observation showed a 35 W enforced ceiling versus 80 W requested/default. Measured temperature was approximately 57 °C, below the reported 92 °C slowdown temperature, with hardware thermal slowdown inactive. These readings establish constrained operation, not a diagnosis of overheating. Battery operation confounds comparison with the earlier 24 fps result.

The workload was unchanged: 115 full-resolution reference photos, Deflicker correction and resize, CUDA selected explicitly, and a 128 MiB display cache forcing repeated eviction/rebuild. No profiler, forced garbage collection, allocator trimming or quality change was introduced. CPU remains the application default.

## Safeguards and cleanup

The actual app scope still had a 2 GiB memory limit, zero swap and group OOM handling immediately before the interrupt. App cgroup limit/OOM counters were all zero and swap usage was zero. The 1.5 GiB diagnostic charged-memory stop, 2 GiB aggregate RSS stop, 3 GiB available-host-memory reserve, 512 MiB free-VRAM reserve, native resource accounting and bounded telemetry remained enabled. Inner/outer deadlines were 7,380/7,440 seconds. No intentional OOM or memory-stop probes ran.

App charged memory and summed RSS use different accounting. The supervisor's own cgroup peak, 36.04 MiB, is not the app footprint. Global GPU memory includes unrelated applications.

After the interrupt, no benchmark or native renderer process remained. Application preview sessions were removed, leaving only `playback/.lock`; normal Mesa/GTK shader caches remained. GPU-wide usage returned to its initial 1,196 MiB. All 33 installed package hashes matched the prior baseline after exit. Original photos were mounted read-only.

Interrupting before normal completion prevented `results.json` from being written. Final frame-order, pause/resume, reset and before/after source-inventory assertions did not execute. Cleanup was independently checked after exit; it must not be confused with passing those planned final assertions.

## Changes and next run

Only diagnostic duration bounds changed: playback now accepts up to 7,200 seconds and the supervisor up to 7,440. Four fake-process supervisor tests passed, including the extended deadline and invalid bounds; excessive GUI duration was rejected before GUI startup. Application code and the installed package were unchanged. Full application/GPU regression suites were not rerun.

The [partial evidence record](../benchmarks/engine/cuda-two-hour-attempt-2026-11-26.json) contains the 60 minute checkpoints, supervisor summary, actual app-scope limits/events at interrupt, package hashes, cleanup and raw artifact hashes. Exact local invocation was `python build-native-foundation/flatpak-gpu/run-gui.py 7200 gui-cuda-two-hour-7200s`.

Next: repeat the complete two-hour unprofiled soak on AC power using a fresh output directory, preserving every memory safeguard. Multi-hour qualification, broader formats/storage/devices and AMD remain open. No rebuild, push or release was made.
