# Development release notes

Unreleased development build. No final release version or publication date has been assigned. The application still reports `0.5.1`; that identifier also belongs to an older tracked bundle and does not identify this development payload. Use the installed commit and [current candidate record](M7_INSTALLED_PREFERENCES.md) to distinguish them. Foundation remains unchanged and is still the default Flatpak branch.

## Editing and delivery

- Organize numbered photo sequences, retain offline clips and persistent clip IDs, and review replacement sources before verified relinking.
- Browse source metadata and use Fit, zoom, pan and source-pixel inspection. Playback uses a bounded native display cache.
- Frame with crop ratio locks and saved crop presets, animated Start/End Pan & Zoom, Straighten/perspective/Flip, Warp and calibrated/manual Lens Correction.
- Trim, retime with editable speed curves, add holds, reduce exposure flicker and inspect the separate or combined output timeline.
- Export separate clips or an ordered combined video using shared delivery profiles, presets, preferences and preflight. Starting export pauses/releases playback; completion and cancellation do not restart it automatically.
- Use software H.264, HEVC, VP9, ProRes, DNxHR and lossless 16-bit FFV1 profiles, including supported 10-bit variants. Explicit NVIDIA H.264 High, HEVC Main and Main 10 encoding was qualified locally with CPU image processing on a Quadro RTX 3000/driver 620.70.06; other combinations are not implied.

## Shared GUI, CLI and MCP

Desktop actions, the headless CLI and local stdio MCP share the application operations for edits, persistence, relinking, timing, delivery and rendering. Edits check project revisions; long-running jobs support status and cancellation. Clip and timeline preview targeting uses one shared resolver.

The running-GUI bridge is opt-in. Set `TIMELAPSE_GUI_SOCKET` to a private endpoint and provide both `TIMELAPSE_GUI_READ_ROOTS` and `TIMELAPSE_GUI_WRITE_ROOTS` as JSON lists of existing absolute directories. Read roots may be empty; write roots must be nonempty and also allow reads. Client scopes can narrow those GUI-owned permissions but cannot expand them. Ancestor directory aliases are resolved, while socket-leaf symlinks and existing endpoints are rejected. Invalid bridge setup leaves the desktop application usable.

See [CLI usage](CLI.md), [MCP configuration and examples](MCP.md) and [running-GUI setup](M6_GUI_AUTOMATION.md). Ordinary GUI launch does not enable a listener.

## Projects and audit fixes

Current saves use project schema **14**. Supported earlier schema versions remain readable and migrate on save; older applications cannot open schema-14 files. Keep a copy before saving a project you still need to open with foundation or an older release. Undo history belongs to the editing session and is not restored by reopening a project.

Atomic publication and stale-save protection are preserved across adapters. Existing file permissions survive replacement, saves sync contents and the parent directory, and a directory-sync failure explicitly reports that publication occurred but crash durability is unconfirmed. Deleted bound projects can be recreated without overwriting a competing new file; overwrite permission does not bypass an existing-file conflict. Non-`.tlmaker` destinations are rejected for project saves.

The audit fixes also harden legacy preset import, reject duplicate crop/timing references, support literal percent signs in source paths, complete cancelled queued scan operations, tolerate malformed worker log bytes and reject native-incompatible frame numbers during scanning. Per-operation catalog lookups avoid repeated scans for large projects. Queued playback preparation can cancel while an export owns the decoder lock. Marked idle export scratch can be reclaimed without traversing replacement directories; persistent-preview crash scratch and older unmarked scratch are deliberately retained.

## Qualified scope and open gates

Linux Wayland is the current desktop target. Conventional SDR/ICC JPEG, PNG, TIFF and still WebP fixtures have explicit native coverage, including exact tested 16-bit PNG/TIFF samples. This is not universal camera-format support. BigTIFF metadata is readable but its pixel decoding is unsupported; RAW development and HDR/float workflows are outside the current scope.

The remaining [M3 format/storage/session limits](M3_FORMAT_STORAGE_SESSION.md) include camera-native alternate formats, physical removable/network storage, longer sessions and user visual acceptance. Physical power-loss behavior, ACL/ownership preservation, calibrated display agreement, comprehensive keyboard/assistive/HiDPI acceptance and broader hardware qualification remain open. AMD processing/encoding, Intel encoding, Windows and macOS are not advertised as qualified. Simultaneous GPU image processing and hardware encoding is also not covered by the local encoding result.

The current `m7-preferences` candidate passes six targeted installed checks including persistent preferences, GUI/CLI/MCP workflows and save protection. Its compiled preferences cache fixes a packaging omission found during the isolated upgrade/rollback rehearsal. Clean-build, isolated update/recovery and candidate records retain separate counts and limits. The [source-material kit](M7_RELEASE_MATERIALS.md) remains incomplete for full native-wheel/runtime reproduction. M7 still requires a tagged final release build, remaining source/distribution review and human acceptance before publication. These notes do not announce a public release.
