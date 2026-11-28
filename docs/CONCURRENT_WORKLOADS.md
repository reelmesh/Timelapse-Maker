# Concurrent GUI, playback and export — 28 November 2026

> Historical assessment. The user chose export as the final workflow stage: [automatic pause and exclusive rendering](EXPORT_WORKFLOW.md) supersede manual queueing and the proposal for simultaneous playback/export.

**The short installed-app workload passes memory containment and correctness checks, but fails smooth playback during export.** No production code, image settings, installed binaries or safety limits changed. The existing shared decode lock lets already cached frames display, then prevents new playback windows from being prepared while export holds it. This is a measured scheduling limitation, not a completed concurrency implementation.

## Workload and observed behavior

The installed Wayland `foundation` app imported the supplied catalog of 11,023 photos / 19 sequences and used the 115-frame clip starting at `P1290001.JPG` (4592×2584 JPEG). CUDA preview used full-resolution Deflicker correction, strength 0.6, window 31, full-frame reference, and a **128 MiB diagnostic disk cache** to force eviction. Both exports used the centered 4032×2268 crop, 3840×2160 ProRes 422 HQ, 10-bit 4:2:2, 24 fps and six admitted encoder threads. CPU/CUDA names refer to image processing; ProRes encoding remains on CPU.

The visible test took **146.2 seconds**. It exercised actual installed GUI actions and runners, with instrumentation around them; it did not inject a replacement rendering pipeline or remove `DECODE_LOCK`.

| Segment | Duration | Painted fps | Buffering | GUI heartbeat p99 / maximum |
| --- | ---: | ---: | ---: | ---: |
| Playback baseline | 10.01 s | 23.58 | 0.00 s | 23.83 / 36.76 ms |
| CPU export queue | 33.41 s | 1.89 | 30.35 s | 18.24 / 90.01 ms |
| CPU recovery | 10.01 s | 21.77 | 0.91 s | 22.01 / 26.04 ms |
| CUDA export queue | 33.84 s | 2.39 | 29.86 s | 18.88 / 38.90 ms |
| CUDA recovery | 10.00 s | 21.19 | 0.91 s | 21.50 / 27.00 ms |

The native encode calls themselves took **27.67 s CPU / 27.34 s CUDA**; queue durations also include preflight, analysis and lock waits. The GUI event loop stayed responsive while playback buffered. All measured workload segments remained focused; focus alone does not prove unobscured presentation. Frame order stayed correct. Recovery resumed within roughly one second, but these short recovery averages do not qualify sustained 24 fps. The final ten-second playback interval delivered **23.1 fps**.

Saving a project while CPU export remained active passed an exact project-model round trip. A duplicate export request retained the existing runner. Cancelling a second CPU render after encoding began completed in **1.20 seconds**, preserved the existing destination's inode/size/mtime, and removed its temporary job directory. Playback then recovered; pause/resume, clip change and reset passed. The cancelled destination was subsequently included in the full packet/decode comparison below.

## Memory and safeguards

The GUI scope's charged peak was **1283.266 MiB**. GUI plus descendants peaked at **1168.926 MiB RSS**; the outer monitor, including launch/guard processes, measured **1215.742 MiB**. GUI RSS alone peaked at **271.316 MiB**. These are different metrics, not additive totals. Playback disk usage peaked at **121.289 MiB**, within the 128 MiB test budget. GPU-wide usage peaked at **509 MiB** and returned to **4 MiB** after cleanup.

The unchanged policy is **1280 MiB MemoryHigh / 2048 MiB MemoryMax / zero swap / whole-scope OOM handling**, with the existing **1536 MiB charged-memory early stop**, aggregate RSS limit, host/VRAM reserves, AC requirement, free-disk reserve, native admission/watchdogs and deadlines. There were **3501 soft-reclaim events**, zero hard-limit/OOM events, zero swap and no guard stop. The two verification scopes peaked at 1282.113 and 179.906 MiB respectively. MemoryHigh is a reclaim threshold, not a hard ceiling; a small overshoot is expected.

## Quality and cleanup

- Both complete exports match their isolated native reference **packet for packet**, including packet timing. All four files fully decode: **460 decoded frames**, 3840×2160, 24 fps, `yuv422p10le`. CPU and CUDA outputs are compared with their respective backend, not asserted identical to each other.
- Independently generated CPU/CUDA export correction curves are identical. Displayed RGB8 preview pixels at source indices **0, 57 and 114** match fresh CUDA native cache output exactly.
- The first preview verifier accidentally retained the CPU default. Its mismatch is preserved in the raw report; the corrected comparison reran only the preview checks with the recorded CUDA backend. A regression test now covers backend selection. This was a verifier correction, not a production image change.
- All **26 diagnostic tests** pass. Temporary playback/analysis/job directories and native workers are gone; the source inventory, all 33 installed hashes, production renderer/application source hashes and containment policy remain unchanged.

The machine-readable [validation record](../benchmarks/engine/concurrent-workload-validation-2026-11-28.json) contains settings, commands, hashes, measurements, guard outcomes and the preserved verifier failure. Raw reports, launchers and generated media remain under ignored `build-native-foundation/concurrent-workloads/`. The legacy raw checkpoint named `playback_10s` spans the whole mixed workload plus its final ten seconds; its aggregate fps must not be read as a steady ten-second playback result. Phase-specific measurements above avoid that ambiguity. Telemetry rings are bounded at 2048 entries; counts/peaks cover the whole run, distributions cover retained samples.

## Superseding product decision

The proposed simultaneous-playback/export work is withdrawn. Export automatically pauses playback and releases preview resources; it owns processing until completion or cancellation. Preserve the safeguards and improve each stage independently. The measurements above remain historical evidence, not outstanding concurrency requirements. See [the current export workflow](EXPORT_WORKFLOW.md).
