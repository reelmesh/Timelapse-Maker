# M4 Pan & Zoom — 28 November 2026

This continuation implements the next approved Framing tool after [Crop](M4_CROP.md). GUI, CLI and local MCP use the same project edits and output clock. Source acceptance passes; the validation section below records its scope. The native candidate was rebuilt locally. Neither the installed Flatpak nor the published release has been updated.

## Project and coordinate contract

Project schema **11** adds a separate per-clip `PanZoom` override in `Project.pan_zooms` and these fields in `RenderSettings`:

| Field | Values and default |
| --- | --- |
| `pan_zoom_enabled` | Boolean; default `false` |
| `pan_zoom_start` | `[left, top, width, height]` or `null`; default `null` |
| `pan_zoom_end` | `[left, top, width, height]` or `null`; default `null` |
| `pan_zoom_motion` | `ease_in_out` (default) or `linear` |

Enabled motion requires both boxes. Coordinates are non-negative integer **stored-raster source pixels**, before delivery scaling and without EXIF auto-rotation. Dimensions are at least two pixels, and each rectangle must fit the supported 32768-pixel coordinate extent. Booleans/floats are not accepted as integer coordinates. JSON lists normalize to immutable tuples.

The effective static Crop rectangle is the motion domain and fixed output canvas. When Crop is bypassed, the full source is the domain/canvas. Both boxes must lie inside that domain and match its aspect ratio to nearest-pixel precision. Choosing a different aspect belongs to Crop; Pan & Zoom does not persist a competing format. Source Fit, zoom and pan affect only the view. Swapping endpoints or changing their sizes keeps the output canvas dimensions fixed; existing delivery scaling and codec validation still apply.

Crop edits retain the saved move. If a changed crop makes the boxes incompatible, source-aware validation rejects the composition instead of silently moving or clipping them. The GUI explains the problem and offers **Reset boxes**; the invalid output view is not presented as valid full-source output. Source-aware GUI Save and native preflight/export check the composition. Offline semantic edits and project storage retain geometry without probing missing media; source dimensions are checked when available.

Versions 1–10 migrate with Pan & Zoom disabled and no motion overrides. Clip IDs, recorded source identity, inclusion/order, timing, crop locks and offline edits are preserved. Schema-11 saves require a compatible new build; older installed builds cannot read them. Use Save As to retain an older project when interchange with an older build is needed.

## Motion and timing

Motion uses the shared `TimingMap` after trim and retiming. For output frame `i` and `N` moving frames, progress is `min(i / (N - 1), 1)`. `linear` uses that progress directly; `ease_in_out` uses smoothstep `t²(3 − 2t)`. A sequence with only one moving output frame uses **End**. Every end-hold frame keeps End and the final mapped moving source frame.

The Python and native implementations interpolate left, top, right and bottom, round each edge half up, then subtract edges to obtain width/height. Interpolating edges avoids a one-pixel overflow caused by independently rounding position and size. Endpoints remain exact, intermediate rectangles stay within the convex endpoint bounds, and sub-pixel aspect differences from integer rounding are resampled into the fixed canvas.

Start/End selection seeks the corresponding first/last moving output frame. **Play move** uses output FPS in the Framing workspace, including when input and output FPS differ; pause retains the move. Viewing motion, selecting an endpoint and seeking do not add history entries. Export retains the established rule: pause/release playback before preparing or rendering, and never restart it automatically.

## Editing and shared operations

The GTK editor offers Start/End buttons and source-box labels, direct movement and resize handles, numeric position/size, Zoom ×, motion choice, Swap, bypass, Reset boxes and Play move. Thin guides have wider invisible hit targets. The End label is separated from Start to keep overlapping boxes selectable. Reset initializes Start to the domain and End to a centered approximately 80% rectangle with matching aspect. Bypass retains both boxes and the motion curve. Pending typed numeric/Zoom text is retained across preview refresh and flushed before Save, export, clip/tool changes and gestures; invalid text prevents saving. The actual-GTK regression for this follow-up passes. Numeric edits, completed drags, swapping and reset participate in project Undo/Redo; switching clips and reopening restore the per-clip move.

`pan_zoom.py` owns normalization, domain/canvas validation and output-frame rectangle calculation. `ProjectSession.set_pan_zoom`, `swap_pan_zoom` and shared `apply_edit` own semantic mutation. Per-clip crop/timing/motion patches are merged before validation and committed atomically. Revision checks reject stale edits. Both legacy and verified relinking remap motion overrides without changing the stored boxes, clip IDs or other edits. Crop preset snapshots remain crop-only.

CLI `edit` and MCP `project_edit` accept the same patch, with the existing clip index, persisted UUID or full reference selector:

```json
{
  "clip": 1,
  "pan_zoom": {
    "pan_zoom_enabled": true,
    "pan_zoom_start": [0, 0, 640, 480],
    "pan_zoom_end": [160, 120, 320, 240],
    "pan_zoom_motion": "ease_in_out"
  }
}
```

This example assumes a compatible 640×480 crop/source domain. `{"clip": 1, "pan_zoom": {"swap": true}}` swaps only the endpoints. `swap` must be exactly `true` and cannot accompany other fields inside `pan_zoom`. Bypass uses `{"pan_zoom_enabled": false}` and retains the boxes. Inspect, save, undo/redo, preflight, rendering and output-frame inspection use the existing shared adapters and MCP scope rules; this does not attach MCP to the live GUI session.

## Native pixels and display preview

The native CPU path preserves full-source RGB16 processing through temporal mapping, then samples the animated rectangle with the existing FFmpeg/libswscale Lanczos resampler into the requested fixed delivery canvas. Existing color conversion, Deflicker, trim/retime, codec and resource checks remain in force. Separate and combined jobs carry each clip's motion settings. Native output-frame inspection receives the requested output index and moving-frame count, using the same motion calculation as export.

Pan & Zoom requires the new native worker and currently supports the CPU backend. Explicit unsupported GPU backends and an unavailable worker fail visibly; the FFmpeg executable fallback cannot silently ignore the move. Other operations retain their existing qualified backend behavior.

The live GTK viewer continues to use its bounded RGB8 source cache and compositor for responsive display. It presents the same mapped source frame, geometry and fixed canvas, but its sampling/display precision is an approximation of native RGB16 Lanczos output. Native output inspection and rendered frames provide pixel-level evidence. This slice does not claim calibrated display, HDR/float processing or GPU motion qualification.

## Validation gate and remaining work

The acceptance follow-up passed **16/16 checks**, including two planning checks and four GUI cases, with native pixels/cancellation, copied real photos, real MCP and retained M2 parity covered. Endpoint-label selection and compact-layout failures from the initial 11-pass/three-failure batch were corrected and passed in that follow-up. The actual unequal-rate Play move case advanced ten output ticks within its three-second post-cache bound. The guarded charged peak was **383.34 MiB**, with zero safeguard events; the native algorithm has not changed since that successful run.

**Final follow-up passed:** after reconnecting AC, all four targeted GUI checks passed, including typed numeric/Zoom Save, invalid text preserving the saved file, clip switching and disabled Play move during export. Charged peak was 309.98 MiB with zero safeguard events. The original pre-launch AC stop and an approval-review timeout are retained as failed launch attempts, not failed media tests. The last independent review found no further consequential issue. **457 focused checks pass** (nine live protocol/media cases excluded). The sixteen-case batch includes two focused planning checks, so it contributes fourteen distinct GUI/media/protocol checks; the four repeated GUI cases do not inflate that total.

The acceptance work covers model/schema migration, atomic/offline history, relinking, output-clock and edge-rounding cases, native source/output pixels, separate/combined rendering, CLI and real MCP, GUI gestures and save/reopen, copied real-photo playback/end hold, and normal/compact/maximized screenshots. Originals are read-only; tests use temporary copies and caches. Heavy jobs remain sequential under the existing memory/swap/disk/time safeguards. No intentional memory-exhaustion suite is part of this slice.

**Evidence:** [validation record](../benchmarks/engine/m4-pan-zoom-validation-2026-11-28.json) records test results, retained failures and follow-ups, candidate/source hashes, resource measurements and screenshots, including the successful final GUI follow-up. Normal, compact and maximized captures were visually inspected against the approved Start/End design. Installation, release publication and user visual acceptance remain separate gates.

After this acceptance gate, continue **Straighten/perspective/Flip**, then Warp and Lens Correction in the approved M4 order. The [M3 boundaries](M3_FORMAT_STORAGE_SESSION.md) are unchanged: user visual acceptance, camera-native alternate formats, physical removable/network storage, longer-duration retention/cadence, unsupported BigTIFF pixel decoding, the misleading malformed-dimension native diagnostic and legacy offline sources without identity baselines remain open. This continuation does not close the whole M3/M4 gate or qualify AMD, other operating systems or a new installed release.

The final follow-up used `gui-pending-retry` in the existing runner. Production/native/test hashes remained frozen throughout; no install or release occurred.
