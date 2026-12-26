# Media · Edit · Deliver workspace study

## Preview walkthrough · 22 December 2026

Open [proof.html](proof.html) locally to try the approved Edit walkthrough. Adjust Exposure ramp, choose Colour drift, change Crop and return to the ramp. Hold B, release it, undo once and open Deliver. The frame, framing, graph position and control values should stay together. The status menu distinguishes Interactive, Accurate, Auto and 1:1. This interaction study uses one illustrative frame, simulated status changes and browser filters. Use the actual Wayland build for pixel or timing comparisons.

## Original study · 4 December 2026

This is an interactive HTML prototype that revises the Figcraft "Professional workspace" study. Open `index.html` in a browser. It loads its images from `../assets`. It covers design only: no application code changed, and every number in it is demo data.

## Decisions (confirmed by the user)

1. **Three pages, as in Resolve: Media · Edit · Deliver.** Import and Sequences merge into **Media**. Framing and Timing merge into a single **Edit** page. Export becomes **Deliver**. This removes the second row of tool tabs and the split between Framing and Timing, which were two tabs for corrections that all apply to the same clip.
2. **Page switcher in a bottom bar**, as in Resolve. The 40 px header now holds only the project name, save state, open/save, undo/redo and panel toggles. The existing app mark is unchanged.
3. **Side-by-side viewers stay the default**, with a switch for Source, Side by side, Wipe and Result. Wipe and the single views give one large image when detail matters.

## Changes from the Figcraft proposal

| Area | Proposal | This study | Why |
| --- | --- | --- | --- |
| Tool access | Tool tabs above the viewer; Framing and Timing on separate pages | 56 px **tool rail** (Frame: Crop, Pan/Zoom, Level, Warp, Lens · Time: Trim, Retime, Deflicker) with a dot on tools active for the clip; keys C Z S W L T R D | Any tool is one click away. Active corrections are visible at a glance. |
| Inspector | Shows only the current tool | **Stacked corrections** in processing order. Each row has an enable switch, a one-line summary and a reset. The active tool expands. | Matches Resolve's Inspector. It shows the non-destructive pipeline and the state of every edit without switching tabs. |
| Values | 32 px fields, text "Reset" links | 24 px fields you can drag to change, paired sliders and fields, and icon resets | Denser. Fits more precise controls with less scrolling. |
| Curves | Fixed panel per Timing tool | **Curve editor** panel that appears for Retime and Deflicker and can be toggled from the header. It has node tools, Bézier/Linear and Fit. | Same workspace relationship as Resolve's curves, without leaving Edit |
| Timeline | Header row with page-level buttons | Full-width HH:MM:SS:FF ruler (no track header: there are no layers), **fx badges per clip**, hatched trimmed regions, amber hold marker, compact Export checkbox, snapping, zoom slider | Shows what was done to each sequence directly on the timeline. Export inclusion stays separate from selection. |
| Transport | Small timecode | Large tabular timecode, In/Out readout, J K L / Space hints in tooltips | Matches standard editor practice |
| Media | Card list of sequences | Folder tree, single viewer with scrubber, **Frame inspector** metadata panel (EXIF, interval, lens match), sequence table (reorder grip, export checkbox, gaps warning, edits) and Separate/Combined output | Combines import, detection, inspection, ordering and output mode in one place, as Resolve's Media page does |
| Deliver | Centered form | Resolve-style: **render settings + presets** on the left, output preview in the middle, **render queue** on the right (one job per included sequence, size estimate, free space), timeline beneath | You can see the planned files, inclusion and progress together. During a render, playback is paused and labeled, and the page bar shows a job indicator. |
| Density | 56 + 40 px chrome, 13 px body | 40 px header + 40 px page bar, 12 px UI text | More room for image and timeline at 1920 × 1080 |

## Kept from the proposal

- Role colors. Lime is limited to the mark and the final **Render** action. Blue is for selection and on states, ivory for guides, cyan for curves, amber for End/holds/warnings, coral for the playhead and green for done.
- Full-width persistent timeline; source-time vs. clip-time labels.
- Editing handles on Source only; Result stays clean.
- Separate files by default; combined mode is chosen in Media.
- Resizable splitters (drawn with hover grips; dragging is not implemented in the study).

## What works in the prototype

Page switching (also Shift+1/2/3); tool rail and keys; per-clip enable switches (these update the rail dots, timeline badges and media table); viewer modes; selecting a sequence from the timeline or the table (double-click a row to open it in Edit); export checkboxes (these update the queue); and a simulated render with Cancel.

Not functional: dragging handles, splitters, curves and numeric values; playback; real image processing (the Result pane shows a CSS crop/rotation preview); keyboard access for splitters. Captures were checked at 1920 × 1000 and 1600 × 900.

## Icon color study (Resolve-style)

Icons are two-tone: a neutral outline with one accent part in a family hue.

**Preference:** Preferences › Appearance › **Icons: Color / Monochrome**. Color is the default. The setting applies live across the whole window, is stored as a UI preference (not in projects or Undo), and survives restarts. Monochrome keeps the same shapes and shows the selected tool and current page in selection blue. In GTK this is one style class on the window root that switches the accent variables, so both looks come from the same icon files. The **Icons** switch in the prototype's page bar stands in for the setting; `?icons=color|mono` sets it from the URL.

| Family | Hue | Where it appears |
| --- | --- | --- |
| Frame tools (Crop, Pan/Zoom, Level, Warp, Lens) | Violet `#b6a5f3` | Rail, Inspector rows, timeline and Media badges |
| Time tools (Trim, Retime, Deflicker) | Orchid `#eba3cf` | Same places |
| Media page | Teal `#7ccfc0` | Page bar |
| Edit page | Violet screen + orchid track (its two tool families) | Page bar |
| Deliver page | Lime (same as the Render action) | Page bar |

The hues sit in gaps between the existing role colors, so they don't read as selection (blue), warnings (amber), playhead (coral) or success (green). Every hue contrasts at least 6:1 with the panels. Teal is the tightest fit, between success green and curve cyan; it only appears on the Media page icon. Color is never the only cue: icons keep their shape and labels.
