# Approved design baseline

> **Superseding direction (approved 4 December 2026):** the Media · Edit · Deliver workspace in [workspace/](workspace/DESIGN.md), with its [prototype](workspace/prototype/index.html). Where it conflicts with the references below (layout, navigation, colour roles, density), it wins. The functional acceptance scenarios below still apply. Implementation status: [WORKSPACE_REDESIGN.md](../WORKSPACE_REDESIGN.md).

These 17 exports preserve the reviewed layouts in the repository. `manifest.json` records their original study paths and SHA-256 hashes. They are design references, not screenshots of implemented features. The interaction requirements in [WORKFLOW_ROADMAP.md](../WORKFLOW_ROADMAP.md) take precedence where a static image predates a later adjustment.

| Area and reference | Acceptance scenario | Milestone |
| --- | --- | --- |
| [First open](import-empty.png), [scanned](import-scanned.png), [maximized](import-maximized.png) | Import real photos; scroll all samples; resize into a sensible thumbnail grid | M3 |
| [Sequences](sequences.png), [file inspector](frame-inspector.png) | Select exports independently of the viewed clip; inspect format-specific metadata; choose separate/combined mode and order here | M2–M3 |
| [Crop](crop.png) | Direct handles, numeric bounds, source/output, Fit/zoom/pan; saved/social presets with removal and Undo | M4 |
| [Pan & Zoom](pan-zoom.png) | Select Start/End boxes directly on Source, with larger invisible hit targets and unchanged thin strokes | M4 |
| [Straighten/perspective](straighten.png) | Single-line rotation or two-line perspective; Flip after Clear Guides with a separator; grid toggle | M4 |
| [Warp](warp.png) | Custom Columns/Rows count **cells**, including 2×2; separate Influence and Diffusion; restrained deformation | M4 |
| [Lens](lens.png) | Profile/manual correction; explicit manual enable and grid switches | M4 |
| [Trim](trim.png) | Inclusive first/last source frames and endpoint holds; controls without the rejected downward-arrow styling | M5 |
| [Retime](retime.png) | Editable nodes and Bézier handles, with per-node properties; conventional widescreen workspace | M5 |
| [Deflicker](deflicker.png) | Preview temporal correction within trimmed/retimed material; bypass and preserve other edits | M5 |
| [Export](export.png) | Format/codec/options, resolution, destination, names, saved/removable presets, progress, log and cancellation | M6 |
| [Preferences](preferences.png) | Persist relevant defaults; apply resource/caching settings to actual engine jobs | M6 |
| [Project](project.png) | New/Open/Save/Save As with unsaved-change protection; compact toolbar icons | M2–M3 |
| [Relink](relink.png) | Reopen moved photos offline, choose a folder through the system dialog, verify replacements and retain all edits | M3 |

Shared rules: centered workflow tabs, small lime identity mark with the agreed spacing, compact project/save/preferences icons near Export, centered framing tool title/buttons, and the manual-preview label aligned to the output image's right edge. Separate-file export is the default; combined mode is selected upstream in Sequences. Timeline Fit shows every element by default; zoom and scrolling reveal detail. Effects compose non-destructively rather than resetting previous edits. No black-and-white look or general-purpose editing-suite expansion.

The earlier `approved-identity` Export variants, `workspace-tabs`, `project-export-study`, `framing-views`, preset-only Warp and initial retime-node studies are superseded where they conflict with these references and the roadmap. Original interactive studies remain in the local visualization workspace; their JavaScript is a prototype, not a production algorithm specification. In particular the latest `framing-review/warp.html` confirms custom cell counts plus Influence/Diffusion, and `project-review/relink.html` carries the manual-folder walkthrough. Do not reconstruct production behavior from the PNG alone.

Every visible implementation slice requires a fresh actual-app comparison at normal, compact and maximized sizes plus the user's walkthrough. This foundation change does not alter the approved layouts.


Trim implementation comparison (26 November 2026): the local installed-app capture is `build-native-foundation/trim-qualification-final/trim.png`, using the same 12–87 / 1-second-hold example as `trim.png`. The implemented layout retains the paired source endpoints, centered tool selector, In/Out fields, timeline guides, Fit all/zoom and held-frame block. At this baseline, Retime still used preset controls; the subsequent comparison below supersedes that view. Deflicker is still pending. See `benchmarks/engine/trim-validation-2026-11-26.json` for runtime checks and build hashes.

Retime implementation comparison (26 November 2026): `build-native-foundation/retime-qualification-final/retime.png` is an actual installed-app capture against `retime.png`. It uses the same source frames 12–87, interior nodes at 38/62, split handles and one-second hold. The production integral yields 81 moving + 24 held frames in this example. Compact, expanded-handle and maximized captures accompany it. The app preserves the main header and clip/tool selector, uses native ± numeric controls and a list icon for legacy choices, and provides a conventional 16:9 preview canvas. Numeric handle entry, overall speed and input FPS supplement the prototype. The transport remains beneath the preview rather than spanning the full workspace; the right editor scrolls when necessary. This comparison is implementation evidence; the user's final visual acceptance remains open. Validation: `benchmarks/engine/retime-validation-2026-11-26.json`.
