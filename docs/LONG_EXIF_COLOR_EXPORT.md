# Long combined exports with explicit color tags — 28 November 2026

The updated [EXIF-aware renderer](EXIF_COLOR.md) passes the full CPU and CUDA combined-export repeat. Both backends preserve every decoded output pixel from the pre-fix renderer while carrying the correct color-primary and transfer tags. The installed production payload, quality settings and resource limits remain unchanged during this qualification.

## Workload and results

The saved project selects two distinct 999-photo sequences, P135 before P128, with independent crop, trim, retime, hold and Deflicker settings. It processes 1,992 trimmed source frames from the 1,998-photo selection. Sources are 4592×2584 JPEGs, cropped to 4096×2304 and exported as 3840×2160, 24 fps, ProRes 422 HQ, 10-bit 4:2:2. Each combined video has **1,911 frames / 79.625 seconds**.

| Backend | Combined export¹ | Complete campaign² | Peak app charged memory | Frames verified |
| --- | ---: | ---: | ---: | ---: |
| CPU | 18m14.9s | 32m46.4s | 1,284.316 MiB | 1,911 |
| CUDA | 18m18.7s | 32m34.6s | 1,284.320 MiB | 1,911 |

¹ Preflight, per-clip Deflicker analysis and combined rendering. ² Also includes full decoding/timestamps, fresh separate references and the added previous-renderer pixel comparison. Guarded scope durations, including startup and baseline-file verification, are 33m02.9s and 32m51.5s. Heavy workloads run sequentially; total guarded campaign time is about 66 minutes.

All **3,822 output frames** pass both comparisons:

- Every current combined encoded-frame payload equals the matching current separate-reference payload, including the clip boundary and final holds.
- Every decoded `yuv422p10le` frame equals the corresponding retained pre-fix output from the same backend. Baseline project settings, sequence order, frame count and output-file SHA-256 are checked before rendering. Old and new encoded packets are intentionally not compared: corrected color tags change ProRes headers.

Both combined files fully decode with continuous 24 fps timestamps. Combined outputs and all four separate references report BT.709 primaries, IEC 61966-2-1/sRGB transfer, BT.709 YUV matrix, limited range, 1:1 sample aspect, HQ profile and `yuv422p10le`. This proves preservation within each backend; it does not claim CPU and CUDA resampling are mutually identical.

## Memory and safeguards

Both export campaigns finish without app swap, hard-limit events, OOM, OOM kills or guard stops. Expected soft-reclaim events occur: 165,505 CPU and 163,015 CUDA. Charged memory includes file cache; those events keep it near the existing 1,280 MiB threshold.

Settled combined-render anonymous-memory medians are **391.7 → 397.1 MiB** across the CPU clip boundary and **411.3 → 421.3 MiB** on CUDA. Within the second clip, the sampled spans are only **0.332 / 0.348 MiB**. Immediately after each combined renderer exits, anonymous memory is about **31.0 MiB**; explicit campaign-completion events report **34.113 / 34.094 MiB**. Periodic samples can precede cleanup, so the chart includes those completion events explicitly.

![Memory during updated-renderer qualification](design/exif-color-long-memory-2026-11-28.png)

Whole-campaign aggregate RSS peaks at 868.500 MiB CPU and 865.625 MiB CUDA. The retained telemetry places both maxima in the added decoded-pixel verifier, which processes old and new videos serially. These campaign peaks therefore should not be compared directly with the earlier campaign's renderer/reference-only RSS peaks. Phase attribution uses estimated clock alignment; earlier samples outside the bounded telemetry tail cannot establish per-phase maxima. Host available memory remains above 20,170 MiB. GPU-wide usage peaks at 311 MiB and returns to 4 MiB after cleanup.

All safeguards remain: app memory high/max 1280/2048 MiB, zero app swap, whole-group OOM handling, 1536 MiB diagnostic early stop, 2048 MiB aggregate RSS stop, 3 GiB host reserve, 512 MiB GPU reserve, 5 GiB disk reserve, AC monitoring, bounded telemetry and original deadlines. Each backend has a 40-minute inner deadline; individual frame-hash commands retain their 180-second timeout. Decoding/rawvideo verification uses two threads and bounded frame-hash output. No intentional exhaustion or global cache flush is performed.

## Integrity and evidence

Original media is mounted read-only. The complete 11,023-file inventory remains unchanged before, between and after the campaigns. Private export and analysis scratch is empty; no native render workers remain. All 35 tracked installed hashes and the memory policy match foundation commit `95857d612ff7f82aa1dcfcaea7c90034a68b81e1037dc47b453a09e8b7750c62`. No production code, installed libraries or codec settings change.

Twenty-six existing guard/diagnostic checks pass. A short guarded smoke check confirms that old/new packets differ while decoded pixels match, and verifies timestamps and explicit tags. Two agents independently review the test design and completed evidence; they do not run media workloads. The earlier 425 production regression checks remain separate evidence and are not unnecessarily repeated.

Report generation has one recorded wrapper issue: hashing retained files triggered expected `memory.high` events in a shared reporting scope. The generic outer wrapper's zero-event assertion returned failure after successful summary/chart generation; the memory-aware inner guard passed, peaking at 1282.309 MiB, with no hard-limit/OOM/swap event. A subsequent guarded verification confirms that only soft reclaim changed, rechecks reports and installed/source integrity, and passes without changing any limit or guard implementation. Both export campaigns themselves use the original separate app scopes and pass both guards. The failed reporting-wrapper result is retained rather than erased.

Raw launchers, reports, saved projects and completed videos remain under `build-native-foundation/exif-color-long/`. [The validation record](../benchmarks/engine/exif-color-long-validation-2026-11-28.json) records hashes, exact measurements, guard outcomes and the reporting issue. The existing [benchmark helper](../benchmarks/engine/combined_export_benchmark.py) now checks delivery tags and supports a retained baseline output; it must be launched through the guards.

## Qualification limits

These are two roughly 33-minute headless CPU/NVIDIA campaigns, not a multi-hour repeated-job soak. GUI responsiveness, AMD, other platforms, broader codec/source matrices, HDR and calibrated-display agreement remain separate qualification work. Cache state is not deliberately controlled. No sanitizer repeat, deliberate OOM probe, reinstall, push, tag or release is performed.
