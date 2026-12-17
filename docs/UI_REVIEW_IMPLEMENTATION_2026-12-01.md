# Human UI review implementation — 1 December 2026

Separate user-approved checkpoint. The main implementation plan is unchanged. M7 source work and unrelated functional work remain paused; M3 limitations remain in `M3_FORMAT_STORAGE_SESSION.md`.

## Agreed scope

- Main navigation stays connected tabs with slightly larger text. Framing/Timing and output selectors use ordinary exclusive lime-selected buttons. Bottom timeline/progress clearance increases 5px, not timeline height.
- Import uses thumbnail/list icons with accessible names and tooltips.
- Sequences has stable equal columns, bounded labels/details and unchanged list objects when order does not change. Full-card drag image follows the cursor; intervening cards animate without committing during hover; one drop commits order. Inspector transport left and zoom right below image.
- Framing tool order and processing chain: Lens → Crop → Straighten → Pan & Zoom → Warp. Source is the previous enabled stage, Output includes the current stage. Equal centred Fit viewports. Settings centred in at most two option rows where practical; Lens camera/lens/manual controls share the first row. Persistent Undo/Redo beside Copy/Paste; ordinary Undo/Redo notifications removed. Separate sequence-start and timeline-start controls.
- Trim has equal fit previews and compact trim/end-hold versus speed groups.
- Retime sequence controls move under the left preview; Presets has its own labelled row. Editable presets use 2–7 linked nodes instead of17.
- Deflicker graph/caption top right, analysis below, no section headings. On/off button lime/grey beneath image left, Use full frame underneath, coordinates always visible right.
- Export render log is a bounded scrolling panel under the left settings, independently of the fixed progress area.

## Compatibility and remaining limits

- Original files and saved coordinates are unchanged. Existing projects intentionally render combined framing effects in the newly requested order. Rotation/flip and normalized Warp operate within the crop canvas. Previously drawn Straighten guides outside a newly cropped image require redrawing; validation reports this explicitly.
- Native CPU rendering is authoritative RGB16; GUI uses the existing reduced RGB8 display/tessellation approach. Unsupported geometry GPU/fallback routes retain their explicit rejection. Cropped-edge filtering retains fused-resampling behavior, rather than writing intermediate image files.
- Legacy retime preset playback remains exact until edited. Editing the reduced nodes makes a custom approximation, with the conversion warning retained. No claim of exact analytic equivalence of the editable node curve.
- Existing unresolved manual lens override/aspect support, full corrected Trim endpoint previews, broad export diagnosis, new transfer CLI/MCP exposure and long-session/hardware/media acceptance remain in the previous UI workflow checklist. Existing GUI/CLI/MCP interfaces and atomic/stale-save protection are retained.
- This is a human review candidate, not release acceptance. No broad code review or full suite is requested or performed.

## Verification

The isolated renderer compile passed under the existing AC/memory/swap/time guards. First focused run: 30 checks passed, covering actual GTK screens at1440×960 and1180×760, stable order models, visible drag preparation/hover/drop, selection and copy/paste, compact controls, stage masks, crop-local geometry, native exact flips and Warp/Pan reference pixels. Screen inspection prompted a fixed left-column Export log and final Lens row/Deflicker heading adjustment; follow-up evidence is recorded with the installed candidate below.

Raw evidence: `build-native-workflow-review/qualification/`. Previous failed/earlier run evidence is retained. The renderer is built separately, without changing an installed binary.

A compact Sequences metadata-height check initially failed at794px; the fixed160px scroll panel now keeps the tested760px window stable. The final normal/compact layout run passes. Drag hover inspection removed overlapping ghost text and keeps the insertion outline stationary; installed checks cover the final source. Meson install entries now include the new UI/pipeline helpers and the existing Copy/Paste helpers, avoiding missing modules in a later clean build.

## Installed candidate ready for human testing

Save and close existing app windows, then launch:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//ui-review
```

Commit: `3aa7b1726ab11171cb78f4cfe06b9caf5c950ef2a1ab0d72b2c2b2175aae8900`. All 5,187 payload entries match the staged candidate; all16 changed module/style files and the isolated renderer match verified source hashes. Twelve installed checks pass: actual normal/compact GTK UI, drag preparation/hover/drop and ordering, start controls, GUI/CLI/MCP bridge, source/renderer identity, and atomic-save/recovery/stale-save protection. Installed evidence: `benchmarks/engine/installed-ui-review-validation-2026-12-01.json`.

Previous branches, foundation default and user settings were preserved. Bundle: `build-native-workflow-review/TimelapseMaker-ui-review-2026-12-01.flatpak`; SHA256 `837abf81e7542dd1176b754420a71c91309fe6713457f514c36d4293cb0d328f`. No broad review, full suite, dependency rebuild or unrelated feature work. Next action is the user's hands-on review.
