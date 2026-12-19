---
name: Timelapse Maker
description: Media · Edit · Deliver workspace for turning full-resolution photo sequences into timelapse video.
colors:
  app: "#111314"
  panel: "#1a1c1e"
  panel-2: "#212427"
  raised: "#2a2e31"
  hover: "#33383c"
  line: "#2f3437"
  line-strong: "#41474b"
  stage: "#0b0c0d"
  ink: "#e9ecea"
  muted: "#a6aeb1"
  dim: "#8a9397"
  selection: "#8fb6e3"
  selection-bg: "#253446"
  selection-line: "#5d86b3"
  lime: "#c5ee91"
  lime-ink: "#14190e"
  guide: "#e6dfcf"
  curve: "#84c8d1"
  amber: "#ebc48a"
  playhead: "#ea8f88"
  success: "#9bc7ac"
  error: "#eeaaa0"
  hue-frame: "#b6a5f3"
  hue-time: "#eba3cf"
  hue-media: "#7ccfc0"
typography:
  timecode:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "17px"
    fontWeight: 500
    letterSpacing: "0.02em"
    fontFeature: "tnum"
  title:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "13px"
    fontWeight: 600
    lineHeight: 1.4
  body:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 400
    lineHeight: 1.4
  label:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "12px"
    fontWeight: 600
    lineHeight: 1.4
  caption:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "11px"
    fontWeight: 400
    lineHeight: 1.45
  group:
    fontFamily: "Adwaita Sans, Inter, Cantarell, system-ui, sans-serif"
    fontSize: "10px"
    fontWeight: 600
    letterSpacing: "0.05em"
rounded:
  inner: "3px"
  control: "4px"
  tool: "6px"
spacing:
  hairline-gap: "1px"
  split: "6px"
  inset: "12px"
  inspector-indent: "30px"
components:
  button:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.ink}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "26px"
    padding: "0 10px"
  button-ghost:
    textColor: "{colors.muted}"
    typography: "{typography.body}"
    rounded: "{rounded.control}"
    height: "26px"
  button-primary:
    backgroundColor: "{colors.selection}"
    textColor: "#0f1823"
    rounded: "{rounded.control}"
    height: "26px"
  button-render:
    backgroundColor: "{colors.lime}"
    textColor: "{colors.lime-ink}"
    typography: "{typography.label}"
    rounded: "{rounded.control}"
    height: "32px"
    padding: "0 16px"
  icon-button:
    textColor: "{colors.muted}"
    rounded: "{rounded.control}"
    size: "30px × 28px"
  field:
    backgroundColor: "{colors.app}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
    height: "24px"
    padding: "0 7px"
  segmented-on:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.ink}"
    rounded: "{rounded.inner}"
    height: "22px"
  tool-rail-button:
    textColor: "{colors.muted}"
    rounded: "{rounded.tool}"
    size: "46px"
  inspector-row-active:
    backgroundColor: "{colors.selection-bg}"
    textColor: "#cfe0f3"
    height: "34px"
  timeline-clip-selected:
    backgroundColor: "{colors.selection-bg}"
    textColor: "{colors.ink}"
    rounded: "{rounded.control}"
---

# Design System: Timelapse Maker

## Overview

**Creative North Star: "The Long Exposure"**

A timelapse is patience made visible: thousands of exact moments, assembled so time reads as motion. The workspace takes on that temperament. Surfaces are calm and dark so the photograph is always the brightest, most saturated thing on screen. Timing is exact: tabular timecode, frame numbers and inclusive In/Out values are shown, never rounded away. Color appears only where it carries meaning.

The structure follows professional editors, DaVinci Resolve above all. There are three pages, **Media · Edit · Deliver**, switched from a bar at the bottom. Edit pairs a tool rail, Source/Result viewers, an Inspector that stacks every correction in processing order, an optional curve editor and a full-width timeline. Controls are **compact and exact**: dense, small and numeric-first, precision over friendliness. The target is a 1920 × 1080 physical monitor; an app-wide Interface scale (see Layout) handles system scaling.

**Key Characteristics:**
- Graphite surfaces in four close steps; depth comes from tone, never shadow.
- Role colors: blue selects, lime renders, ivory/cyan/amber/coral annotate the image and time.
- Two-tone icons with family hues: violet frames, orchid times.
- 12 px UI text, 24–26 px controls, tabular numerals everywhere numbers change.
- The existing camera-and-clock mark, unchanged.

## Colors

A cool graphite ground with pale, low-chroma role colors that stay legible over photographs.

### Primary
- **Exposure Lime** (lime): the identity mark and the final **Render** action only. Text on it is Lime Ink.

### Secondary
- **Selection Blue** (selection, selection-bg, selection-line): the current tool, the selected sequence, on switches, checked boxes, primary non-render actions and render progress.
- **Print Ivory** (guide): image geometry such as crop bounds, level lines, warp mesh and lens grid. Always backed by a dark hairline so it holds over bright photos.
- **Curve Cyan** (curve): editable curves and Pan & Zoom *Start*.
- **Dusk Amber** (amber): Pan & Zoom *End*, endpoint holds, and warnings such as missing frames.
- **Coral Playhead** (playhead): the playhead and its marker in every time view.
- **Settled Green** (success): completed renders and passed checks. **Soft Red** (error): errors only.

### Tertiary: icon families
- **Frame Violet** (hue-frame): Crop, Pan & Zoom, Level, Warp, Lens.
- **Time Orchid** (hue-time): Trim, Retime, Deflicker.
- **Media Teal** (hue-media): the Media page icon. Deliver uses Exposure Lime. The Edit icon combines violet (screen) with orchid (track).

### Neutral
- **App Black** (app), **Panel Graphite** (panel), **Panel Step** (panel-2), **Raised Graphite** (raised), **Hover Graphite** (hover): the surface ladder, darkest to lightest.
- **Stage Black** (stage): behind images and graphs only.
- **Line** / **Strong Line**: dividers and field borders.
- **Ink**, **Muted**, **Dim**: primary, secondary and tertiary text.

### Named Rules
**The Brightest Thing Rule.** Nothing in the chrome may be brighter or more saturated than the photograph. Role colors stay pale (high lightness, low chroma).

**The One Lime Rule.** Lime appears on the mark, the Deliver icon and the Render button. Never on selection, toggles or decoration.

**The Family Hue Rule.** Icon hues live only inside icon accent strokes and fills, never on backgrounds, text or state. Users can switch them off in Preferences › Appearance › Icons (Color / Monochrome); in Monochrome the active tool and page fall back to Selection Blue.

**The Dim Floor Rule.** Dim text (5.5:1 on panel) is for metadata on panel or darker surfaces only. On Raised Graphite it drops to 4.4:1, so use Muted there.

## Typography

**UI Font:** Adwaita Sans (falls back to Inter, Cantarell, system UI). One family carries everything.

**Character:** a workhorse system sans, set small and steady. Hierarchy comes from weight and color rather than size jumps.

### Hierarchy
- **Timecode** (500, 17 px, tabular, +0.02em): the transport timecode only.
- **Title** (600, 13 px): app name and selected-clip name in the Inspector header.
- **Label** (600, 12 px): panel headers, Inspector row names, clip names, emphasized values.
- **Body** (400, 12 px, 1.4): controls, fields, table cells.
- **Caption** (400, 11 px): hints, summaries, metadata, ruler time, status.
- **Group** (600, 10 px, uppercase, +0.05em): rail and Inspector group headings (FRAME, TIME, FRAMING, TIMING) and Media metadata sections.

### Named Rules
**The Tabular Rule.** Every number that changes over time or sits in a column (timecode, frame counts, sizes, coordinates) uses tabular figures.

## Layout

The design canvas is 1920 × 1000 (a 1920 × 1080 monitor minus desktop bars). The window has a 40 px header (project, undo/redo, panel toggles), the page body, and a 40 px page bar with Media · Edit · Deliver centered.

- **Edit:** 56 px tool rail; Source and Result viewers (side by side by default, with Source, Wipe and Result modes); 352 px Inspector; a 250 px curve editor appears for Retime, Deflicker, Exposure ramp and Stabilize (its camera-motion sub-timeline); 208 px full-width timeline. Panels are separated by 6 px splitters and are resizable.
- **Media:** 272 px folder tree, single viewer with scrubber, 352 px Frame inspector, 300 px sequence table beneath.
- **Deliver:** 360 px render settings, output preview, 380 px render queue, timeline beneath the preview.
- **Rhythm:** 12 px panel insets, 32–34 px panel and row headers, 4–8 px gaps inside control groups.

**Interface scale.** The minimum is a 1920 × 1080 physical monitor; system scaling is ignored by that check. An app-wide Interface scale preference resizes text, control metrics, icons and custom-drawn overlays together, so users can match their system setting. See DISPLAY_REQUIREMENT.md.

## Elevation & Depth

Flat. Depth comes from the four-step graphite ladder and 1 px lines; there are no shadows except a small one under slider thumbs and wipe handles, which sit over images. Images and graphs sit lowest, on Stage Black. Active state is shown with color or a lighter surface, never lift.

### Named Rules
**The Tone Not Shadow Rule.** To separate two regions, step the surface or draw a line. Never add a drop shadow to a panel or card.

## Shapes

Small, square-ish corners: 3 px inside segmented controls and tags, 4 px on controls, fields and timeline clips, 6 px on tool-rail buttons. Image overlays use 1–1.5 px lines with small square (crop) or round (mesh, curve) handles. Icons are 16 px with a 1.5 px stroke (12–14 px inside badges); each has a neutral outline plus one accent part.

## Components

### Buttons
- **Default:** Raised Graphite, 26 px tall, 4 px corners; Hover Graphite on hover.
- **Ghost:** transparent with Muted text; lightens on hover. Used in panel headers ("Reset clip", "Fit").
- **Primary:** Selection Blue with dark text, for non-final actions like "Analyse clip".
- **Render:** Exposure Lime, 32 px, the only lime button in the app.
- **Icon button:** 30 × 28 px, Muted glyph. Pressed toggles use Raised Graphite with Ink.

### Segmented controls
App Black track with a 1 px line; the selected segment is Raised Graphite with Ink. Used for viewer mode, zoom, handle type, output mode and Icons.

### Fields
- **Style:** App Black fill, 1 px Line border, 24 px tall, tabular text.
- **Numeric fields** can be dragged sideways to change the value (shown with an east-west cursor). X/Y/W/H pairs sit two per row with a dim axis letter.
- **Dropdowns** show a small chevron; sliders pair with a 64 px numeric field.

### Tool rail
46 px square buttons with icon and 10 px label, grouped under FRAME and TIME. The selected tool uses Raised Graphite. A small blue dot marks tools that are on for the selected clip.

### Inspector
Corrections are stacked in processing order under FRAMING and TIMING. Each 34 px row has, left to right: expand chevron, on/off switch, family-colored tool icon, name, a one-line summary, and a reset icon. The active tool's row is tinted Selection Blue and expanded. Disabled rows dim their name and icon.

### Timeline
Full width, with no track header (there are no layers). It has a toolbar, an HH:MM:SS:FF ruler and one row of duration-proportional clips. Each clip has a 22 px header (name, family-colored correction badges, an Export checkbox) above a filmstrip. Trimmed ends are hatched, and holds are an amber bar. The selected clip has a 2 px Selection Blue outline. Excluded clips stay visible with a faded filmstrip.

### Viewers
Labeled *Source* and *Result* headings sit outside the image on Stage Black panes. Editing overlays (Ivory, Cyan, Amber) appear on Source only. The transport has a large timecode on the left, controls in the center, and In/Out and frame count on the right.

## Do's and Don'ts

### Do:
- **Do** keep the photograph the brightest, most saturated element on every screen.
- **Do** keep the timeline visible on Edit and Deliver for every tool.
- **Do** show exact values (frames, pixels, seconds) next to every on-image handle.
- **Do** keep export inclusion (checkbox) separate from selection (click) everywhere.
- **Do** use the family hue for a tool's icon wherever that tool appears: rail, Inspector, badges.

### Don't:
- **Don't** use lime for anything but the mark, Deliver and Render.
- **Don't** put family hues on text, backgrounds or state; they are icon-only.
- **Don't** add track headers, layers or visibility toggles to the timeline.
- **Don't** use shadows for panel depth.
- **Don't** treat a drawn prototype control as proof that the feature is implemented.
