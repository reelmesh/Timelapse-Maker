# M6 semantic acceptance — local CPU source gate

This gate checks that the implemented application workflows have shared GUI, CLI and MCP semantics. It is a focused acceptance exercise, not the broad code review reserved for the user's other model, a human visual sign-off, or a claim that every M6 hardware/runtime requirement is complete.

## Coverage map

| Workflow | GUI/shared operation | CLI and MCP coverage | Existing focused evidence |
| --- | --- | --- | --- |
| Import, create, inspect, save and reopen | ProjectSession, scoped scan workers, ProjectFile atomic storage | `scan/create/inspect/edit`, `project_*`; attached `gui-file/gui_file` | M2 acceptance; M3 workspace/recovery; M6 GUI actions |
| Selection, viewing, ordering, separate/combined mode | Shared project edits and timeline model | `edit` / `project_edit` / `gui_edit` with select/view/combine_sequences | M5 timelines; M6 end-to-end case |
| Crop/ratio locks, Pan & Zoom, Straighten/perspective/Flip, Warp, Lens | Validated framing snapshots, shared native geometry | Corresponding crop/pan_zoom/straighten/warp/lens patches; metadata/profile discovery | Recorded M4 slice gates; M2 integration geometry parity |
| Trim, Retime nodes/speed/holds, Deflicker | TimingMap and shared exposure analysis | Timing patches through edit/project_edit/gui_edit | M5 timeline gate; M6 end-to-end case |
| Crop and delivery presets, protected built-ins, remove/restore | Shared independent preset libraries; GUI removal Undo | Crop/delivery preset command/tool families | M4 crop; M6 delivery presets (53 checks) |
| Delivery codec/container/profile/quality/FPS/size | Shared codec catalog, planners and render settings | `delivery-profiles`, capabilities.delivery_profiles, settings edits | M6 profiles/preflight (88 checks) |
| Preferences | Shared revision-checked GSettings writer and runtime snapshots | preferences-get/set and preferences_get/set | M6 Preferences (71 checks) |
| Metadata, native source/output previews, timeline navigation | Shared metadata, frame_preview and timeline operations | frame-inspect/preview, timeline-inspect; matching MCP tools | M3/M4/M5 source gates |
| Running viewer, Fit/zoom/pan, display captures, history | Actual GTK session and scoped local bridge | gui-inspect/edit/history/viewer/capture; matching MCP tools | M6 GUI session/viewer (27 checks) |
| Verified relink and offline recovery | Shared identity review/recheck/apply and GUI asynchronous completion | relink-review/relink; project_relink_*; gui_file relink_review/relink | M3 verified relink; M6 GUI actions and end-to-end case |
| Playback, export preparation, progress and cancellation | Existing GUI playback queue and shared render_project | gui-playback/export/operation; render/validate and MCP render/job tools | M6 GUI actions (104 checks); new buffering-stop regression |
| Preflight, overwrite policy, failure preservation | Shared source/geometry/native encoder checks, storage admission and atomic publication | CLI validate/render, MCP render_validate/render_start; attached GUI export | M2/preflight and M6 profile/action gates |

The CLI can reproduce a saved project without a display. Long-lived headless MCP sessions and attached GUI sessions remain deliberately distinct; their session/revision/job identifiers are not interchangeable. Preferences and preset libraries are application resources, while creative settings and actual preset values persist in the project. Transient viewer navigation does not rewrite creative settings. Display captures do not substitute for native RGB16 export verification.

## Fresh acceptance

A focused real-stdio MCP workflow controls the actual GTK window through import, two-clip crop/trim/retime/hold/Deflicker edits and reordered combined delivery, then Save/Open, verified relinking to a copied photo set and export. The saved project is also rendered by a display-independent CLI process and a separate headless MCP session. Decoded RGB16 outputs, frame counts, persisted clip IDs/order/settings and source integrity are compared. Fixtures are tiny synthetic RGB16 photographs; prior real-photo acceptance is not repeated.

Acceptance also checks Stop during combined-clip buffering. This exposed a gap: the bridge stopped the play button without cancelling the timeline's pending restart. It now calls the same `cancel_resume` operation as the GUI's Cancel buffering control, and inspection reports buffering as pending playback/busy. Export may still take ownership and cancel buffering through its existing admission path.

**Result: 3 passed, 0 failed, 0 skipped in 18.05 seconds.** The guarded application scope peaked at 287.46 MiB, with no memory-limit/OOM events or guard stops. The third check reruns existing separate/combined export and cancellation behavior affected by playback admission. Existing GTK/GLib deprecation warnings remain; they are not acceptance failures.

Fresh results and source hashes are recorded in `benchmarks/engine/m6-semantic-validation-2026-11-28.json`. Earlier evidence in the table is retained rather than rerun or added to a misleading aggregate pass count.

## Remaining gates

The subsequent [runtime/installed-bridge continuation](M6_RUNTIME_BRIDGE.md) closes the local HEVC Main 10 and installed x86_64/Python 3.14 bridge gaps below; those were pending at this source-only checkpoint. Hardware, human and release gates remain open.

- Runtime/hardware work remains separate: HEVC Main 10 needs a compatible x265 build; hardware video encoding and NVIDIA/AMD/platform combinations need explicit implementation/qualification where exposed. Software CPU rendering is what this gate verifies.
- Installed-sandbox bridge access, packaging/install and M7 release qualification remain pending. The source tests run inside the existing guarded runtime, not a newly installed app.
- Human visual acceptance, camera-native alternate formats, physical removable/network storage and longer sessions remain under [M3 limitations](M3_FORMAT_STORAGE_SESSION.md). Other recorded native format/diagnostic limits remain unchanged.
- Full-suite review, accessibility/system-dialog/scaling qualification, long workloads and broad code review were not repeated here. Filesystem race boundaries and GSettings cross-process compare-and-swap limitations retain their existing documentation.

There is no new schema, native binary, installation, release or remote push. Finishing this source-level semantic gate does not close the remaining M6/M3/M7 requirements.
