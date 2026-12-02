# M3 format, local storage and session acceptance

This continuation extends [real-photo browsing/recovery](M3_REAL_PHOTO_ACCEPTANCE.md) through the same GUI, CLI and standalone MCP operations. The user chose to proceed with available local data. The supplied original catalog is MPO/JPEG; no removable or network filesystem was mounted, and no original TIFF photo set was available in the checked project/Pictures locations.

## Coverage and boundaries

| Area | Exercised behavior | Boundary |
| --- | --- | --- |
| Formats | Copied original MPO plus photo-derived JPEG, PNG8/16, transparent PNG, TIFF16, multipage TIFF, still WebP and BigTIFF; metadata, source-region pixels and persisted crop/reopen through GUI/CLI/MCP | Converted fixtures are 96×64; synthetic low-bit detail tests precision but does not qualify native 16-bit camera photos. BigTIFF metadata and native decoding are separate capabilities. |
| Invalid media | Truncated PNG and invalid bytes labelled TIFF; error display, return to valid media, retained edits and unchanged project/output files | These are malformed inputs, not proof of all unsupported-container handling. |
| Storage | Actual directory permission denial, missing-parent saves, Unicode/space paths and names, local source offline/restore and split-folder relinking | Runs on local btrfs. Renaming a temporary source directory simulates unavailability; it does not test a physical disconnect, network timeout, I/O failure, disk-full condition or crash durability. |
| Session | One GUI and long-lived real MCP session, separate project files with equal semantic state; repeated playback, scrub, 1:1/pan/Fit, edit/Undo/Redo, save/reset/reopen and final CLI comparison | Finite lifecycle endurance on the supplied 115-photo CPU sequence; no sustained 24-fps, multi-hour, GUI-attached MCP or leak-free claim. |

Source originals stay read-only. Format and storage fixtures are private copies; the session uses read-only links. The installed application, schema and native renderer are unchanged.

## Inspector fix

A failed preview could leave the last valid image's basic format, size and dimensions visible in Sequences. The GUI now refreshes the sequence identity independently of decode success and clears those basic fields while a preview is unavailable. The malformed-source acceptance returns to a valid image and checks that its metadata and saved crop recover. The shared decoder and headless error behavior are unchanged.

## Format and storage results

Eight variants decode successfully and agree across GUI source tiles, CLI and real MCP PNG results. **BigTIFF metadata is readable, but the candidate native decoder rejects its pixels.** PNG16 and TIFF16 match every tested literal 16-bit sample exactly. PNG8, first-page TIFF8 and lossless WebP match independently invoked FFmpeg RGB48 output exactly; they differ from ideal `8-bit sample × 257` by at most 214 of 65,535 levels on these fixtures. The latter is a measured conversion difference, not a universal precision guarantee. No processing settings changed.

The first format attempt failed because its test assumed ideal RGB8 sample replication. The corrected test retains exact literal RGB16 assertions, requires exact independent RGB48 conversion parity for the RGB8 fixtures, and records the difference from ideal replication. The original failed report is retained.

Local storage checks pass actual kernel permission-denied saves and missing-parent saves without changing prior files, bindings or dirty edits. Offline/restore works within GUI and MCP sessions, and recovery into two Unicode-named replacement folders preserves IDs, ordering, edits and saved state across GUI/CLI/MCP.

One native diagnostic defect remains: a truncated file with missing or invalid decoded dimensions can report “source exceeds configured working-memory budget.” The source admission check in `native/renderer.cpp` uses that message for both invalid dimensions and excessive estimated residency. This was not an observed memory exhaustion; rejection is safe, but the explanation is misleading. Split that lower-dimension diagnostic from the unchanged budget checks in a future candidate rebuild. The error-state screenshot confirms the preview is blank and stale inspector values are cleared.

## Qualification policy

All media checks run sequentially with the existing 1,280/2,048 MiB soft/hard app limits, zero swap, 1,536 MiB early stop, AC/host/GPU headroom checks and 5 GiB disk reserve. The ten-minute session uses explicit 780-second inner and 840-second outer deadlines, within the existing guards' duration ranges. Short checks retain 240/300-second deadlines. Source/test hashes are frozen during each run.

Session telemetry retains a 2,048-sample heartbeat ring plus whole-run count/maximum. Resource checkpoints follow thumbnail/native/detail cleanup, after reopening the same semantic snapshot. Retention assertions compare cycles 3–5 with the final three: GUI RSS growth under 64 MiB, aggregate GUI/descendant RSS growth under 96 MiB, at most four additional GUI file descriptors, two additional GUI threads and no extra descendants. These are finite regression bounds, not a general memory guarantee. At least eight cycles must complete in the ten-minute mode. Every cycle requires more than ten distinct presented source indices; callback counts are not physical display or uninterrupted-cadence evidence.

## Evidence

**251 focused regressions and four distinct guarded checks pass:** the format matrix, malformed media, local storage recovery and ten-minute GUI/MCP lifecycle. Short session smoke repeats are not additional distinct checks. Raw logs, reports, source manifests and screenshots are under ignored `build-native-m3-matrix/qualification/`; the durable record is [m3-matrix-validation-2026-11-28.json](../benchmarks/engine/m3-matrix-validation-2026-11-28.json).

The long session exercises **75 cycles over 605.762 seconds**, with 8,905 presentation callbacks and 8,905 playback render submissions. Each cycle advances through 100–115 distinct source indices. Whole-run heartbeat maximum is **44.71 ms**. Late versus warm settled RSS changes are **31.715 MiB for the GUI / 32.066 MiB aggregate**. Handle/thread/descendant counts remain within their fixed acceptance bounds. This measures repeated lifecycle responsiveness, not uninterrupted playback cadence.

The long campaign peaks at **762.676 MiB charged memory**; the largest peak across this slice is **911.758 MiB** in the initial smoke/storage batch. There are no hard-limit/OOM/swap events or guard stops. Final host-level inspection finds no media/MCP workers or private cache/scratch files. Native candidate and installed-application hashes are unchanged.

An earlier timed attempt failed immediately with zero presentations despite a ready cache and responsive UI heartbeat. Its cause was not established. Foreground setup passed a short smoke before the successful repeat; the final harness records actual GTK ticks and render submissions and never injects playback ticks. The failed attempt remains in the evidence alongside the first format-reference failure. No failed batch is reported as an all-green run.

## Remaining M3 acceptance

User visual acceptance and source/storage coverage beyond these explicit fixtures remain open. A physical removable drive or mounted network share is needed to qualify those storage environments. Native camera-origin alternate formats, sustained cadence and longer than the measured session remain separate checks. Preserve these limits while continuing the planned M4 framing, M5 timeline and M6 delivery/Preferences/automation work; do not restart completed local checks without a changed path or qualification need.
