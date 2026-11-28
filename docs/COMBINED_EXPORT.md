# Combined export — 28 November 2026

Sequences owns **Output → One file per sequence / One combined file** and **Sequence order…**. Separate files remain the default. The order list is virtualized and offers keyboard-accessible move-earlier/later buttons. Unchecking a sequence keeps its edits; rechecking appends it to the selected order. Switching output mode preserves the order. Mode/order are unavailable while exporting.

Project schema 7 saves the mode and ordered selection with each clip's crop, trim/hold, Retime and Deflicker settings. Versions 1–6 open as separate-file projects. Save/Open, undo/redo and folder relinking preserve mode/order. Older app builds cannot open newly saved schema-7 projects.

Export inherits those choices, shows one planned file and its summed frame count/duration in combined mode, and provides no competing mode switch. A combined filename uses the project basename (or source-folder name), `_combined_`, codec and output FPS. Existing successful output is replaced only after the entire render succeeds. Missing selected sequences fail explicitly instead of silently disappearing from the output.

## Processing and safeguards

`combined.py` orchestrates a single native encoder/container through a bounded streaming manifest. Each clip has its own decoder, color conversion, correction, crop/resize and timing graph. Clip resources are released before the next clip; encoded timestamps continue across boundaries. The encoder drains once at the end, including delayed MP4 frames. There are no intermediate videos or extra compression passes. Combined ProRes uses two encoder threads conservatively; the existing budget-admitted parallelism for separate exports is unchanged.

Every clip is preflighted before Deflicker analysis/rendering. Output dimensions, sample aspect, pixel format, color metadata, FPS and encoder configuration must match. Incompatible clips are rejected; no implicit stretching, padding or precision reduction is added. Use compatible framing/resolution or export separately. Planned-file metadata checks dimensions asynchronously; native checks remain authoritative for the complete contract.

Deflicker is analyzed independently per trimmed sequence. Source-sized samples are released after each analysis; only the compact gain curves remain on disk for rendering, with source signatures rechecked. Curve scratch is capped at 5 GiB with a 5 GiB free-space reserve. The manifest is capped at 64 MiB, 10,000 clips and 64 KiB per argument record; total output is capped at ten million frames. Large filter expressions use the existing bounded temporary graph files.

The native memory budget, GPU admission checks, preview-resource release before export, disabled Play, bounded logs and atomic-output cleanup remain active. Success, failure and cancellation remove this operation's scratch and private output directory; a forcibly killed native child is also cleaned by its Python owner. Killing the entire application still relies on the existing abandoned-cache lifecycle. Output settings never lower image precision to meet a memory ceiling.

## Scope

This implements combined **delivery** and saved sequence ordering. A multi-clip Framing/Timing timeline, combined playback, transitions, additional canvas-fit policies and CLI/MCP command surfaces remain separate work. NVIDIA CUDA and CPU are exercised; AMD and other operating systems remain unqualified.

## Verification and installed result

**538 distinct checks pass**, including 385 renderer/Deflicker/playback checks and 153 affected GUI/project/export checks. The latter 153 also pass against the installed payload. One compiler-dependent test is skipped and four intentional memory-exhaustion probes are excluded. Earlier fixture failures and the visually discovered popup issues are recorded in the validation record, with the corrected cases passing.

CPU and CUDA combined FFV1 exports match separately rendered **16-bit decoded pixels exactly**, with reversed order and independent crop, trim, speed, hold and Deflicker. MP4 delayed-frame draining and ProRes HQ validate exact frame counts and continuous presentation timestamps. Tests cover 128 clips, invalid/truncated manifests, incompatible geometry, late decoding failure, changed analysis sources, queued/active cancellation and a forcibly killed native child. Failed/cancelled exports preserve the existing destination and clean scratch. The GTK tests cover save/reopen, undo/redo, mode switching, row numbering/boundaries, planned output and disabled playback during export.

Two full-resolution 24-frame source segments produce **48-frame 3840 × 2160, 24 fps, 10-bit ProRes HQ** combined outputs with Deflicker. CPU takes **35.245 s** and CUDA **35.802 s**, including preflight, analysis, render and full decode verification. The campaign's peak app charged memory is **952.871 MiB**. No swap, memory-limit/OOM event or guard stop occurs. Source media is mounted read-only and its inventory is unchanged. These are short workload checks, not a full-catalog or long-session qualification.

Installed checks peak at **360.801 MiB**. All **35 tracked payload hashes** match; cleanup confirms unchanged memory policy, no render workers or temporary cache jobs, and global GPU memory back at **4 MiB**. Private FFmpeg and CUDA libraries are unchanged. Local foundation commit: `1e0d053fe2c84d917d45104662733730e268b2d4406e4edec3c8a6d549e7e054`. No release, tag or remote push was performed.

See the [validation record](../benchmarks/engine/combined-export-validation-2026-11-28.json). Raw launchers, logs and reports remain in ignored `build-native-foundation/combined-export/`.

The actual installed screens retain the approved hierarchy, styling and compact controls. Visual checks use three study stills, separate from the full-resolution workload above.

![Installed Sequences workspace](design/implemented-combined-sequences-2026-11-28.png)

[Sequence-order controls](design/implemented-sequence-order-2026-11-28.png) · [Combined Export workspace](design/implemented-combined-export-2026-11-28.png).

## Longer qualification follow-up

The subsequent [EXIF color follow-up](EXIF_COLOR.md) updates the renderer to carry explicit source sRGB primary/transfer declarations, including combined exports. The [long updated-renderer repeat](LONG_EXIF_COLOR_EXPORT.md) now verifies all 3,822 output frames against previous-renderer decoded pixels and current separate references, with correct tags and unchanged safeguards. This is a later payload than the original long campaign below.

The [longer combined-export campaign](LONG_COMBINED_EXPORT.md) now verifies two 999-photo clips on CPU and CUDA, producing 1,911-frame 4K ProRes HQ outputs with per-clip Deflicker and timing. All 3,822 output frames match separate-render references; full decode/timestamps pass. Approximately 29-minute campaigns peak at 1,285.977 / 1,284.246 MiB with unchanged safeguards and verified cleanup. The installed payload and quality settings remain unchanged. This extends the earlier short checks; many-clip and multi-hour repetition remain separate qualification work.
