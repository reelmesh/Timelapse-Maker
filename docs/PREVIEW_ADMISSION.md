# Preview-first export admission — 28 November 2026

> Historical assessment. The user chose export as the final workflow stage: [automatic pause and exclusive rendering](EXPORT_WORKFLOW.md) supersede manual queueing and the proposal for simultaneous playback/export.

**The first admission step is implemented: an export requested during playback waits visibly until playback is paused.** It then waits for preview resources to finish closing before starting. This fixes the silent playback stall measured in the [combined-workload assessment](CONCURRENT_WORKLOADS.md). It is conservative exclusive scheduling, **not a dynamic shared-memory allocator or simultaneous preview/export decoding**. The policy applies to all GUI exports until aggregate reservations are qualified.

## Why the work remains exclusive

The existing native working-memory estimates for the tested 4592×2584 source are:

| Operation | Existing reservation estimate |
| --- | ---: |
| 4K export with the minimum two encoder threads | 1294.48 MiB |
| 1280×720 preview preparation | 844.48 MiB |
| Both, before GUI/context headroom | **2138.95 MiB** |

Even the two-thread combination exceeds the existing 2048 MiB app cap before accounting for the GUI. Six-thread export alone estimates 1832.73 MiB. These conservative admission estimates are **not measured RSS**, and lowering them merely to allow concurrency would not establish safety. No estimate, native watchdog, scope limit, image-quality setting or cache ceiling was relaxed.

## Behavior and implementation

- Render captures selected sequences, destination and project settings immediately. While playback runs, the progress text, log and notification explain that the export is queued and ask the user to pause playback.
- Queued cancellation starts no native renderer and creates no export output. Duplicate requests retain the existing queue entry. A cancelled queue cannot subsequently start through its timer callback.
- On pause, admission cancels outstanding preview preparation and waits for the cache worker and directory cleanup to complete. Closing a file descriptor alone is not treated as completed cleanup.
- Active export blocks playback preparation and defers new still/thumbnail requests; the user receives an explanation if they press Play. Saving remains available. Preview requests resume when export finishes; playback restarts when the user presses Play again.
- Export preflight now uses the same `DECODE_LOCK` as the other native processing paths. Previously, preflight could overlap preview decoding outside that lock.
- Closing the window cancels queued/active exports, and late completion callbacks cannot restart preview work. Cleanup failures cancel admission rather than starting an export with unreleased resources.

Only `timelapse_maker/app.py` changes in the installed application. Rendering, color conversion, Deflicker calculations, encoder selection, native binary and GPU modules are unchanged. No new dependency, project format, preference or layout was introduced.

## Real-photo qualification

The same 115 distinct full-resolution JPEGs, crop, full-frame Deflicker reference (strength 0.6/window 31), CUDA preview and **128 MiB diagnostic playback cache** were used. The visible candidate run took **164.99 seconds**, with a 10-second waiting period before each 4K ProRes HQ export. The wait was followed by an explicit automated pause; **exports made no progress during the waiting periods**.

| Segment | Painted fps | Buffering | Result |
| --- | ---: | ---: | --- |
| Playback baseline | 23.89 | 0 s | Playback active |
| CPU export queued | **23.59** | **0 s** | No export runner calls |
| CUDA export queued | **23.77** | **0 s** | No export runner calls |
| Final ten-second playback | 23.56 | — | Playback recovered |

Once paused, the CPU/CUDA export queues completed in **32.28 / 31.33 seconds**. Playback was intentionally stopped during those intervals; those zero-paint intervals are not a concurrent-playback performance result. The GUI event loop remained responsive. Initial recovery periods average 22.17/22.20 fps and include cache rebuilding; uninterrupted 24 fps across transitions is not qualified. All workload segments recorded zero unfocused time, which is context rather than proof of unobscured presentation.

Queued cancellation, duplicate suppression, active-export playback rejection, project saving during encoding, pause/resume, clip changes and reset passed. Cancelling a replacement after encoding began completed in **1.19 seconds** and preserved the completed destination's inode/size/mtime. Its contents were subsequently included in the packet/decode verification.

Displayed frame order passed. The legacy raw readiness-order boolean is false: two frames prepared just before intentional pauses were discarded, then prepared again after restart. Neither discarded frame was presented or painted. Their indices were 63 and 55; the raw frame records retain that evidence. Do not treat the mixed-workload global fps/target flag as steady playback qualification.

## Memory, quality and tests

The GUI scope charged peak was **1281.918 MiB**; GUI plus descendants peaked at **945.695 MiB RSS**, compared with 1168.926 MiB in the previous combined test. The outer monitor including launch/guard processes measured 992.773 MiB RSS. GUI RSS alone peaked at 268.703 MiB. These metrics are not additive. Filesystem warmth and desktop scheduling were not controlled, so the difference is an observation, not a general memory-reduction guarantee.

There were **1110 soft-reclaim events**, zero hard-limit/OOM events, zero swap and no guard stop in the GUI run. GPU-wide usage peaked at 311 MiB. The unchanged controls remain: 1280 MiB soft reclaim, 2048 MiB hard cap, zero swap, whole-scope OOM handling, 1536 MiB charged-memory early stop, aggregate-RSS/host/VRAM/AC/free-disk checks, native admission/watchdogs and deadlines. Quality verification peaked at 1281.883 MiB with no guard stop.

Both complete exports match isolated references **packet for packet**, including timing, and match the previous campaign's CPU/CUDA packet digests respectively. All four files fully decode: **460 frames**, 3840×2160, 24 fps, 10-bit 4:2:2. Displayed preview pixels at source indices **0, 57 and 114** match fresh CUDA output exactly. Correction curves match between CPU/CUDA jobs.

**89 final candidate-runtime tests pass**, including 28 application tests and 13 actual GTK workspace tests. An initial workspace assertion observed a closed descriptor before directory cleanup finished; it now waits for the explicit cleanup-completion count. An earlier 188-check source regression pass covered application, playback, Deflicker and diagnostics before the final shutdown check was added. The original test report is preserved. An installation-launcher attempt stopped before mutation because its working directory was `/tmp`; the retry resolves the repository from the script path.

See the [validation record](../benchmarks/engine/preview-admission-validation-2026-11-28.json) for final installation hashes, post-install checks and cleanup receipts. Raw reports, launchers, previous application source and generated media are retained under ignored `build-native-foundation/preview-admission/`.

The local `foundation` installation is now commit `688e24e3f16f8544cd0492ee19d0148acceecd25dd5dd20ef3ed9baed4ea681f`. All **76 post-install application/project/diagnostic checks pass**. All 33 tracked installed hashes match the tested candidate; only `app.py` differs from the prior installation. Final cleanup finds no native workers or temporary playback/analysis/job directories, GPU usage returns to 4 MiB, and all 11,023 source files retain the same inventory fingerprint. Renderer, GPU modules and memory policy are unchanged.

## Superseding product decision

The proposed simultaneous-playback/export work is withdrawn. Export automatically pauses playback and releases preview resources; it owns processing until completion or cancellation. Preserve the safeguards and improve each stage independently. The measurements above remain historical evidence, not outstanding concurrency requirements. See [the current export workflow](EXPORT_WORKFLOW.md).
