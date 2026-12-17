# Minimum display and persistent workspace

Status: design specification only. On 4 December 2026 the user explicitly deferred implementation of the startup check until UI approval.

## Proposed acceptance rule

Require a landscape monitor of at least **1920 × 1080 physical pixels**. The check ignores system display scaling (decision of 4 December 2026): the app does not try to account for every screen and scaling setting.

The app instead provides its own **Interface scale** preference, applied app-wide, so users can match their system setting. The workspace fits when `logical width ÷ interface scale ≥ 1920` and `logical usable height ÷ interface scale ≥ 1000`. Examples, not measured results:

| Monitor | System scaling | Logical desktop | Interface scale that fits | Physical text size vs. 1080p at 100% |
| --- | --- | --- | --- | --- |
| 1920 × 1080 | 100% | 1920 × 1080 | 100% (default) | Same |
| 1920 × 1080 | 125% | 1536 × 864 | 80% | Same |
| 1920 × 1080 | 150% | 1280 × 720 | 67% | Same |
| 3840 × 2160 | 200% | 1920 × 1080 | 100%, or up to 200% for larger UI | Same or larger |

Default: 100%, or the largest scale that fits the current monitor if 100% does not. Users can choose a smaller scale (more workspace) or a larger one (bigger UI, until it no longer fits). Changing it applies live and is stored as a UI preference, never in projects or Undo history.

Implementation notes for GTK4. There is no per-app scale factor on Wayland, so the setting must drive three things together:

1. **Text:** multiply the system `gtk-xft-dpi` value rather than replacing it, so accessibility Large Text still applies.
2. **Generated stylesheet:** scale control heights, padding and `-gtk-icon-size` from the density tokens.
3. **Custom-drawn widgets:** viewer overlays, handles, curves and the timeline read the same factor.

Photo pixels are unaffected; viewers keep Fit/100% semantics. System dialogs and portals (file chooser) follow system scaling. Hit targets must not drop below a usable size at small scales; qualify this during implementation.

The authored application canvas is **1920 × 1000**, reserving 80 px vertically for desktop panels/chrome. The eventual implementation must obtain the actual usable area and verify the window fits; 80 px is a design allowance, not a guarantee about every Linux desktop. Open maximized on a qualifying monitor. Do not span two individually undersized displays to meet the threshold, force a monitor mode, change user scaling, or silently hide the timeline.

## Startup and recovery

Before loading the editing workspace, evaluate available monitors and the intended/restored target. If the restored target is unsuitable but another monitor qualifies, offer that monitor. If none qualifies, show the small “A larger display is required” message with detected effective size, minimum size, Check displays again and Quit. The Figcraft retry navigates directly to Crop to demonstrate successful recovery; it does not detect hardware.

For a display change during editing, preserve unsaved edits and offer a qualifying monitor or a recoverable display message. Do not destroy state, silently quit, or alter a running export merely because display geometry changes. Monitor APIs, fractional scaling, usable-area reporting and this recovery behavior must be qualified during implementation.

## Timeline and icons

Keep the timeline on Crop, Pan & Zoom, Straighten, Warp, Lens, Trim, Retime, Deflicker, Crop focus and Crop result. Retime/Deflicker graphs occupy their own region above it. Playback position must remain synchronized when switching tools. Filmstrip, time ruler, playhead and transport remain visible together.

Use 14 px icons with consistent strokes inside 32 px or larger primary controls. Tool/workflow navigation retains labels. Icon-only common actions need tooltips and accessible names. Keep the existing functionality; icons improve recognition rather than replace controls or remove precision fields.

## Resizing within the supported workspace
The minimum desktop requirement remains in force. Resizing panels must preserve at least a 184 px project timeline; curves and paired viewers have their own bounds. The user can redistribute available space rather than shrink the entire UI. See PANEL_BEHAVIOR.md. Nothing in this revision enables startup enforcement in the application.
