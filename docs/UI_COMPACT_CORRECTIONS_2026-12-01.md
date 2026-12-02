# Compact UI corrections — 1 December 2026

Implements the second agreed human-review list. Main implementation plan unchanged; unrelated functional work and M7 remain paused. Foundation, earlier development candidates and user preferences are preserved.

## Changes

- Framing/Timing tool buttons, clip dropdowns and Sequences output options reduced from about 42px to 32px high (75% target rounded to GTK pixels); main navigation tabs unchanged.
- Sequences instructions right-aligned on the output-options row. File details now use horizontal label/value pairs and a 220px panel instead of 160px, retaining a stable layout during preview loading.
- Framing Source/Output names and dimensions share each viewport header with right-aligned frame counters; Output also includes duration. Removed the separate resolution/counter rows and unparented duplicate Fit labels. Zoom groups centred beneath each viewport, about 26px high instead of 34px, with smaller horizontal padding.
- Timing frame/duration counters move into the viewport header. Sequence settings and Deflicker controls sit directly below the image rather than against the timeline.
- Trim has a centred single-row trim/hold group, separator, speed/duration and labelled presets. First/Last and seconds abbreviated on screen with full tooltips/accessibility labels to fit 1180px windows. Sequence timeline controls and reset buttons keep their existing sizes.
- Retime presets show selection with lime buttons, without a duplicate preset-name label. Conversion warning is a graph tooltip/accessibility description. Add/remove node controls sit at the right of the source-frame row; handle coordinates are always expanded, centred below it. Reset/load actions and summary share a row.
- Deflicker explanation follows its analysis-window field: “Larger windows smooth brightness over more frames.” Analyze again, Show correction and status share one row. On/off button has a 2px border in both states.
- Export settings request their natural height; the render log expands into remaining space with a 10px gap, remaining above the fixed progress area. On smaller windows, settings and log scroll independently.

## Verification and limits

Nine targeted checks pass: actual normal 1440×960 and compact 1180×760 GTK layouts, button-height bounds, equal viewport widths, header placement, stable progress under log growth, sequence selection/order/drag/copy-paste, and existing Timing control behavior. The first run exposed an overwide Trim row; its failure is retained, and the corrected run passes. Screens were inspected in the qualification output.

Evidence: `benchmarks/engine/ui-compact-validation-2026-12-01.json`; raw output/screenshots: `build-native-ui-compact/qualification/`.

No renderer changes, native/dependency rebuild, broad code review or full media suite. The previous checkpoint's functional limitations remain documented in `UI_REVIEW_IMPLEMENTATION_2026-12-01.md` and `UI_WORKFLOW_REVISION_2026-12-01.md`; M3 limitations remain unchanged. Compact Retime can still scroll to reach lower controls; handle coordinates are permanently expanded, not hidden behind a disclosure.

## Ready for review

Installed branch: `ui-compact`; commit `e824830ae699cc54f09aaca94380a4b9103b306cd6569eba62c4c90b8be59991`. All 5,187 payload entries match the staged build, with only the five qualified UI/style files changed. Two installed smoke checks pass (actual GUI screens and source/renderer identity). Existing branches, default foundation and preferences preserved.

Save and close existing app windows, then launch:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//ui-compact
```

Bundle: `build-native-ui-compact/TimelapseMaker-ui-compact-2026-12-01.flatpak`. SHA256: `e4f705d56212573ac4786f142b18a829afc6d5a27f5cfbf730593d8cc51d9e5c`. Installed evidence: `benchmarks/engine/installed-ui-compact-validation-2026-12-01.json`. Next: user review; unrelated work remains paused.


The user approved this UI and authorized the previously deferred functional fixes. The subsequent [functional candidate](FUNCTIONAL_FIXES_2026-12-01.md) preserves this layout and the `ui-compact` installed branch. Further visual polish remains deferred.
