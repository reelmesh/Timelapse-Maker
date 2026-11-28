# CUDA cold-start soft reclaim — 27 November 2026

**Longer follow-up:** the [thirty-minute cold-start soak](CUDA_SOFT_RECLAIM_SOAK.md) sustains 23.9957 fps within the same memory envelope. It records a small GUI-memory rise while bounded telemetry fills; the five-minute comparisons below remain the policy-selection evidence.

Adding **1,280 MiB soft reclaim** to the existing local Flatpak scope reduced the controlled cold-launch peak from **1,541.313 MiB to 1,283.086 MiB**. The application now completed five minutes of corrected playback at **23.9897 fps**, with 62 loops and a 70.786 ms maximum paint gap. The previous [cold launch without soft reclaim](CUDA_COLD_LAUNCH.md) stopped at the diagnostic safeguard before measured playback.

The **1,536 MiB diagnostic stop, 2 GiB hard cap, zero swap and all other safeguards remain unchanged**. No image-processing code, preview dimensions, precision, installed binary or cache budget changed. This closes the observed cold-start budget failure for this short workload; broader and longer qualification is still required.

## Smallest effective change

The existing [scope configuration](../packaging/flatpak-memory.conf) now contains:

```ini
[Scope]
MemoryHigh=1342177280
MemoryMax=2147483648
MemorySwapMax=0
OOMPolicy=kill
```

`MemoryHigh` asks the kernel to reclaim memory and throttle allocations above a soft threshold. It can be exceeded and does not replace a hard cap. This uses the platform's existing memory controller instead of adding cache eviction to the renderer or advising away original photo pages. See [systemd resource controls](https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html#MemoryHigh=) and the [kernel memory-controller documentation](https://docs.kernel.org/admin-guide/cgroup-v2.html).

The setting is installed in the existing app-specific user scope on this qualification machine, with its previous contents saved under `build-native-foundation/cuda-soft-reclaim/previous-memory.conf`. It applies to new instances of this app ID, including CPU runs and other installed branches. It is **not automatically installed by the package**, a universal GPU budget, or a change to the host native-worker runner. The [Flatpak containment guide](FLATPAK_GPU.md#containment) documents setup and rollback. No broader host policy was changed.

## Matched cold-copy comparisons

Each candidate used the same private, byte-identical `/app`, `/usr`, GPU libraries and 115 full-resolution photos as the preceding investigation. Before each launch, only the private copies received cache advice; `mincore` verified zero resident pages across **31,613 payload files and 115 photos**. Original/global caches were not flushed. All pixel settings, Deflicker settings, source ordering and the 128 MiB two-window display cache stayed identical.

| Policy | Charged peak | Playback | Maximum paint gap | Outcome |
|---|---:|---:|---:|---|
| Previous: no soft threshold | 1,541.313 MiB | Not reached | Not qualified | Diagnostic stop |
| 1,024 MiB soft reclaim | 1,027.117 MiB | 23.5067 fps / 300.042 s | 523.464 ms | Completed; not selected |
| **1,280 MiB soft reclaim** | **1,283.086 MiB** | **23.9897 fps / 300.046 s** | **70.786 ms** | **Selected** |

The 1 GiB candidate contained memory but showed a poorer playback result: its first three minute rates were 23.38, 22.90 and 23.25 fps. It narrowly passed the harness's coarse 23.5-fps gate, but that alone was insufficient to select it. The 1.25 GiB candidate's minute rates stayed between **23.9647 and 24.0147 fps**, with **7,198 presented frames**, correct frame order, no held frames and no focus loss. Its maximum loop gap was **54.882 ms**. Analysis took 7.071 s, initial preparation 1.009 s and the first pass 4.720 s.

![Soft-reclaim comparison](../benchmarks/engine/cuda-soft-reclaim-2026-11-27.png)

The selected run's GUI + worker RSS peak was **768.293 MiB**. Its charged peak was **258.227 MiB lower** than the previous cold run, leaving **252.914 MiB below the diagnostic stop**. Charged memory and summed process RSS measure different things. After reset, charge was 812.164 MiB, including about 122.328 MiB anonymous memory and retained file cache; retained kernel file-cache charge is not equivalent to live image buffers.

The kernel reported 37,289 soft-threshold events for the 1 GiB candidate and 27,954 for the selected candidate. These are event counts, not bytes reclaimed or failure counts. Recorded full memory-pressure stall time was 252.533 ms and 187.143 ms respectively. These measurements do not prove that reclaim was the sole cause of every timing difference. The comparison supports the less aggressive setting for this workload; it is not evidence that the same budget is optimal on every machine.

Live mappings verified the selected GUI and CUDA renderer used private-copy inodes, with no mapped libraries from `/run/parent`. The host kernel, loaded GPU driver, shared host files and driver disk caches were not reset. These were **cold-copy launches, not cold boots**.

## Telemetry and checks

The benchmark now records the effective `memory.high`, before/after memory-pressure totals and per-key memory-event deltas. It accepts only `high` increases when a positive soft threshold is configured below the 1,536 MiB diagnostic stop. Changed hard-limit/OOM/other event counters, negative counters and incomplete/malformed accounting still fail. The effective soft threshold must also remain unchanged during the run. The outer supervisor is unchanged.

**25 diagnostic tests passed**, including configured versus unconfigured soft-reclaim events, hard-limit/OOM failures, malformed accounting and the existing supervisor/power checks. Under the selected policy, **31 installed CUDA/CPU precision and reusable-cache checks passed with no skips**:

- Independent Lanczos resize references, stride handling and full-range 16-bit values.
- Exposure correction before resizing and exact CPU/GPU native-worker output comparisons.
- Byte-identical fresh versus reused preview windows across both CPU and CUDA workers.

These small precision tests peaked at 294.031 MiB; they validate output under the selected policy without deliberately creating memory pressure. Real cold playback exercised reclaim. Installed processing code is unchanged, and no intentional OOM/allocation-to-failure test ran. No broad application regression suite, sanitizer rebuild or export-performance campaign was repeated for this configuration-only processing change.

Both playback runs retained app-wide 2 GiB hard containment, zero swap, OOM grouping, native admission checks, 1,536 MiB diagnostic early stop, 2 GiB aggregate RSS stop, 3 GiB available-host reserve, 512 MiB free-global-VRAM reserve, AC-disconnect stop, 480/540-second deadlines and 2,048-entry telemetry rings. Both exited 0; no diagnostic stop, hard-limit event, OOM, swap use or outer-guard failure occurred. The precision checks used the same containment, charged-memory early stop and outer hardware/power guard, with a shorter 180-second inner deadline.

Independent cleanup confirmed no remaining renderer/benchmark processes, only `playback/.lock` in both preview caches, and GPU-wide memory back at **4 MiB**. All **33 installed hashes, 33 private app hashes and 115 photo-copy hashes** matched. The original 11,023-file / 43,962,287,616-byte inventory was unchanged, with metadata SHA-256 `d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.

The [evidence record](../benchmarks/engine/cuda-soft-reclaim-validation-2026-11-27.json) retains both candidates, quality results, pressure/event data, source/install/artifact hashes, baseline reference and final installed policy. Raw scripts/results are under `build-native-foundation/cuda-soft-reclaim` and `build-native-foundation/flatpak-gpu`.

Next: qualify a longer cold-start session under the selected policy, then larger sources/exports and broader storage/device coverage. A five-minute run does not transfer the earlier two-hour qualification to this new policy. AMD remains untested, and the historical two-hour peak still lacks a retrospective category breakdown. No rebuild, commit, push or release was made.
