# Export is the final workflow step

Product decision, 28 November 2026: export is the destination of the workflow. Simultaneous playback/export is not planned. Performance work should improve playback and export independently, retaining bounded memory, GPU support, multithreading within each stage and image quality.

## Application behavior

1. **Render Selected** validates the request and captures the selected sequences, destination and settings.
2. Playback pauses automatically. Play is disabled immediately, including during preparation. The progress bar resets and shows **Preparing export…**.
3. Existing preview preparation is cancelled and preview resources finish closing before the render worker starts. The user does not need to pause playback manually.
4. Progress, logs, cancellation and project saving remain available. Playback cannot be restarted through the button or a programmatic toggle while export is preparing or running.
5. Completion, cancellation or failure re-enables Play. Playback stays paused until explicitly restarted. Preparation cancellation starts no renderer; active cancellation preserves an existing completed output and cleans temporary files.

The existing decode lock, native admission checks, worker watchdogs and memory policy remain in force. This change only modifies the GUI lifecycle in `app.py`; it does not change the renderer, codecs, color processing, Deflicker, crop/resize precision or cache budgets. Early validation errors leave playback unchanged.

## Roadmap correction

The previous [concurrent-workload assessment](CONCURRENT_WORKLOADS.md) and [manual-pause admission](PREVIEW_ADMISSION.md) remain historical evidence. Their proposals for a shared allocator to enable simultaneous preview/export are withdrawn. Automatic pause replaces manual queueing. This is the intended product workflow, not a temporary concurrency limitation.

Continue stage-specific performance and memory work, larger-source/export qualification, remaining approved UI features, and AMD/platform testing. Bounded parallel decoding/encoding **within a stage** remains useful; asynchronous GUI updates keep the interface responsive during export.

## Qualification on the supplied photographs

The bounded Wayland test used the same 115 full-resolution JPEGs and 4K, 10-bit ProRes HQ settings as the verified baseline. It passed automatic pause, disabled/programmatic-playback rejection during preparation and encoding, cleanup before rendering, duplicate suppression, project saving, cancellation before launch and during encoding, and explicit playback restart afterward. Both completed exports fully decode (230 frames total); all encoded packet digests and correction curves match the previous verified baseline. The three sampled display frames also match exactly. No additional reference renders were needed because renderer/library hashes, settings and source inventory were unchanged.

The GUI run lasted **142.97 seconds**. CPU/CUDA export phases took **32.24 / 31.55 seconds**; active cancellation completed in **1.16 seconds** and preserved the completed destination. Displayed frame order passed. The global playback-fps target includes deliberate export pauses and is not an acceptance criterion for this lifecycle test.

Peak charged memory was **1281.996 MiB**; GUI plus descendants peaked at **939.051 MiB RSS**. No swap, hard-limit/OOM event or guard stop occurred; 1106 soft-reclaim events are expected under the unchanged 1280 MiB MemoryHigh policy. The 1536 MiB diagnostic stop, 2048 MiB hard cap, zero-swap policy, native watchdogs and host/VRAM/AC/free-disk/deadline guards remain unchanged. These results qualify this workload, not arbitrary formats or platforms.

**95 candidate-runtime regression checks pass**, including real GTK workspace tests. The local foundation build changes only `app.py`; all 33 tracked payload hashes are verified. Full provenance, final post-install checks and cleanup receipts are in [the validation record](../benchmarks/engine/export-workflow-validation-2026-11-28.json). Raw reports, launchers, generated media and the previous application source remain under ignored `build-native-foundation/export-final-step/`. No release or remote push is part of this change.

Final installed checks: **82 passed**. Cleanup confirms unchanged source inventory, no native workers or temporary playback/analysis/job directories, and GPU usage back at **4 MiB**. Installed commit: `c17a0962451db7e8b38d58f1d7425377290325c0c23535f1ae5a724c97a6f5a2`.

Subsequent delivery-preset update: see [Export presets](EXPORT_PRESETS.md). It preserves this final-stage playback policy and updates only preset UI/storage; the installed commit above is the historical lifecycle baseline.
