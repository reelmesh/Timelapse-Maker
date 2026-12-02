# M3 inspector, viewer and workspace continuation

This source slice follows verified relinking and schema 9. It adds shared metadata and source-pixel inspection, transient GUI viewer controls, and closes concrete New/Save As/view-selection recovery defects. It does not change the project schema or install an application build.

## Shared behavior

`metadata.inspect_file` detects JPEG/MPO, PNG, classic TIFF/BigTIFF and WebP from headers. It returns dimensions, bytes, sample depth and available capture/color/profile declarations. Optional missing fields are omitted; PNG transparency, TIFF pages, MPO image count and animated WebP frame count are descriptive only. Reads are capped at 2 MiB and 4,096 records with cancellation and file-change checks. Unsupported/corrupt/oversized headers fail explicitly; the GUI can still display a successfully decoded preview without those optional fields. No new production dependency or whole-image Python decoder is introduced.

The GUI calls this operation on its existing image worker and discards superseded results. CLI `frame-inspect` and MCP `frame_inspect` use the same operation via durable clip IDs, validate zero-based original-source indices and retain project state. MCP checks the configured scope and expected revision.

The shared `preview_region_command`/`frame_preview` operation inspects a source rectangle at original scale through the existing native color path. CLI `frame-preview`, MCP `frame_preview` and the GUI use this path. Individual rectangles are 2–1152 pixels on each axis and native bounds validation rejects invalid crops. Headless PNGs retain RGB48 precision and the 8 MiB transport limit; GTK converts those pixels for its existing display path. Source coordinates follow the stored-raster orientation policy. Reduced output previews retain existing crop/scale/exposure semantics; full-resolution region inspection is specifically source inspection.

## Viewer and workspace

Sequences and Framing expose Fit and zoom controls; source inspection adds 1:1. Middle-drag pans. Focus a viewer and use `+`/`−`, `F`, or arrow keys for zoom, Fit or pan. Source and Output retain separate transient viewport states. Crop overlay/hit testing uses the same viewport transform, so zoom/pan never enters project history or changes source-coordinate crop values.

At source scale or larger, the GUI covers the visible source with at most four native tiles. It reuses the single image executor, cancels stale work, prioritizes playback and waits for inspection to release before export. Very large viewports exceeding four tiles explicitly retain a reduced preview until zoomed in. Fit responds to window sizing. Type-specific inspector details scroll within the available workspace so optional fields do not force a taller window.

New clears a catalog even when a project has no import root but retains external clips. The viewer's clip picker lists all available clips, including clips excluded from export. Dirty New/Open/Close choices, chooser cancellation, failed/stale Open, failed Save As, offline edits, successful Save As and reopening are covered alongside existing verified relink recovery.

## Acceptance and remaining gate

**459 focused checks, nine distinct guarded GUI/media workflows and six official SDK protocol checks passed.** The final combined campaign peaked at 301.016 MiB charged memory; the final viewport/layout check peaked at 234.977 MiB, with no hard-limit/OOM/swap event or guard stop. No media/MCP workers or nonempty private scratch remained. Initial failed layout attempts are retained in the record.

Validation evidence and exact source hashes are recorded in `benchmarks/engine/inspector-validation-2026-11-28.json`. Guarded native/GTK checks use the established 2 GiB memory cap, zero swap, early-stop threshold, AC/headroom/disk checks and unchanged CPU native candidate. Screenshots compare the existing approved inspector/crop composition at normal, compact and maximized sizes. Synthetic high-frequency images establish that 1:1 inspection returns source detail lost in the reduced preview; real CLI/MCP clients verify original-scale pixel parity and read-only inspection.

The [real-photo continuation](M3_REAL_PHOTO_ACCEPTANCE.md) now checks all supplied catalog headers/navigation indices, representative render submission, brief playback, saved workspace and GUI/CLI/MCP copied-media recovery. It also fixes Source controls disappearing when geometry changed labels during GTK snapshot. The [format/storage/session continuation](M3_FORMAT_STORAGE_SESSION.md) now adds alternate-container fixtures, local storage failures and ten-minute GUI/MCP lifecycle checks. The broader M3 gate remains open for the user's visual acceptance; camera-native formats, physical removable/network storage and longer durations remain qualification boundaries. BigTIFF pixel decode remains unsupported even though its metadata is readable. Combined interactive playback/timeline, other framing tools, GUI-attached MCP, installed SDK distribution, AMD and other operating systems remain outside this slice. The installed foundation Flatpak is unchanged and cannot read schema-9 saves; preserve older project copies when switching builds.
