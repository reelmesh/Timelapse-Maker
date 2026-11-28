# Export workspace — 28 November 2026

This follows the later approved Export study (`export-review/export.html`) and the user's final-stage export decision. Delivery uses two columns: settings and destination on the left, a static framing reference and planned files on the right. Full-width progress and expandable logs sit below. The default window shows both progress bars; compact windows scroll when advanced controls need more room.

## Connected behavior

- Incomplete or invalid custom dimensions clear stale plans and disable Export until valid. Hidden Export controls do not rebuild during preview interaction; unchanged menus retain their widgets.
- Format filters the compatible codec choices. Format, codec, resolution and presets use compact list-icon menus. The profile/bit-depth row reports the renderer's actual fixed configuration; it does not imply selectable profiles that the engine does not implement.
- Advanced encoding exposes CRF for the supported quality-based codecs and disables it for ProRes, DNxHR and FFV1. Custom size fields appear only for Custom resolution. Existing preset saving, Update, removal/Undo and project persistence remain intact.
- Planned files use the same filename function and TimingMap as rendering. Visible rows show dimensions, output FPS, output-frame counts and duration, with full paths in tooltips. Metadata failures are visible; native preflight is authoritative.
- Gtk.ListView virtualizes rows. One worker handles visible-row metadata requests; pending work coalesces, stale generations are ignored, the cache holds at most 64 entries, and closing stops further work. Source headers and timing calculations run off the UI thread. Reopening or replacing a catalog invalidates the list even when the project settings themselves are unchanged.
- Export retains automatic playback pause and resource-release admission. Delivery controls are disabled during export. Overall progress reports the file batch; current progress distinguishes checking, brightness analysis and rendering. Completed file paths are logged. Failure opens the log. Logs retain at most 2,000 lines; long progress labels ellipsize instead of forcing a wider window.
- Cancel is disabled when idle. Completion, cancellation and failure restore delivery controls and Play availability without restarting playback. Existing finished files survive queued cancellation or failed preflight.

## Visual comparison and remaining limits

The approved two-column hierarchy, lime styling, compact selectors, destination row and lower render section are now present in the real GTK app. The photographic visual check uses three stills copied from the approved study, not a full-sequence benchmark. Default and compact captures are retained with the qualification evidence.

The subsequent [combined-export slice](COMBINED_EXPORT.md) connects mode/order upstream in Sequences; Export inherits them and adds no competing mode toggle. Additional encoder-profile choices remain pending. The static preview is labeled **Framing preview** and **Framing only**; it does not promise final encoded quality or every correction. Native output naming is preserved, including its longer collision-resistant filenames. Preferences and full CLI/MCP coverage remain separate roadmap work.

## Verification scope

The tests cover preset/project regressions, planned-file refresh after reopen, geometry/timing summaries, compatible format/codec switching, fixed-profile quality sensitivity, native two-file export, queued cancellation, failed preflight preserving completed outputs, progress accounting, incomplete custom-size validation, hidden-workspace refresh suppression, bounded logs and a synthetic 1,000-sequence list with stale-result rejection. Both small ProRes outputs are fully decoded by ffprobe to verify profile, pixel format, dimensions and frame count.

Only `app.py`, `workspace.css` and the new `export_ui.py` change in the installed payload. Meson includes the new module. Native binaries, private libraries, source photo catalog, CUDA processing, color/precision and all memory limits are unchanged. These checks do not repeat the earlier full-resolution export/playback soaks, qualify additional hardware/platforms, or publish a release.

## Installed result

The candidate and installed foundation build each passed **130 checks** (the same checks repeated). Installed checks took **25.770 seconds**. Peak app charged memory was **310.12 MiB** for the candidate and **327.75 MiB** for installed checks. No swap, memory-limit/OOM or guard-stop events occurred in these test runs. All **34 tracked payload hashes** were verified.

Cleanup confirms unchanged memory policy, no native render workers or temporary preview jobs, and global GPU usage back at **4 MiB**. Installed commit: `ba5aa3d27c4f454e06f402c7a6a5e27558a157bb64ef9af8bf5b6f2495429c1f`.

See the [validation record](../benchmarks/engine/export-layout-validation-2026-11-28.json) for provenance and limits. Raw reports and launchers remain under ignored `build-native-foundation/export-layout/`.

![Actual installed Export workspace](design/implemented-export-2026-11-28.png)

[Compact view with advanced controls](design/implemented-export-compact-2026-11-28.png).
