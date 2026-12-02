# User-directed UI and workflow revision

This is a separate implementation checklist. The main implementation plan, M7 backlog and M3 limitations remain intact. The user's latest direction is to lock in the complete UI before deeper functional qualification. Preserve all installed builds; supply a separate candidate for review. Use focused tests, no broad code review (the user will use another model).

## Agreed scope (conversation decisions 1–72)

- [ ] Header (1–5, 29–32): centred connected folder tabs including Export; consistent gaps and vertical alignment; 3–4 px between app/project names; remove square window-control backgrounds; remove redundant page titles, retain section headings.
- [ ] Import (6–14, 26–28): muted sample borders; thumbnail/list views and size control; select/deselect by clicking; Select all/Invert; only Review sequences confirms membership and proceeds. Start all selected as a reversible default (initial state was not settled). Preserve excluded clips' edits for re-inclusion.
- [ ] Sequences (9–28): imported-only slim thumbnail/info/order rows, click to inspect; drag and Up/Down reorder, no membership checkboxes. Two output buttons, separate default. Open in Framing confirms pool/mode/order. Multiple clips before confirmation get a helpful Framing empty state; one clip can enter directly. Revisiting confirmed framing allowed; pool/mode/order changes invalidate confirmation but retain edits.
- [ ] Framing layout (33–38, 60–61): persistent 2 px viewport borders; connected tool sub-tabs above viewers; clearly grouped settings using available width; integrated timeline toolbar/border. **Timeline height unchanged** (#37 withdrawn).
- [ ] Framing behavior (39–46): commit valid pending edits on navigation; carry all enabled corrections into Timing/Export; Warp mesh visible independently of Apply; synced rotation slider with one undo per drag; investigate exact Panasonic profile mismatch and provide manual camera/lens selectors without inventing calibration or weakening compatibility checks.
- [ ] Playback and transfer (47–51, 56–58): same ordered selected pool on timeline in both output modes; default Play sequence loops active clip; distinct Play all icon explicitly traverses pool; selecting/editing a clip restores local focus. Copy framing settings, paste all/chosen tools to one/multiple targets, validate compatibility/dimensions, one undo; do not alter timing/membership.
- [ ] Trim (52–55, 59): End hold toggle and frames/seconds; disabled retains value; speed percent plus linked moving target duration, hold separate; 50/100/200/400% presets; Reset trim bounds only, Reset all bounds/speed/hold only.
- [ ] Retime (62–65): five compact preset buttons, visible editable curves and Custom state after edit; graph/timeline/preview playhead sync; separate node editing, sequence settings, presets and reset/example groups.
- [ ] Deflicker (66–67): activation button/status in settings; distinct analysis/reference/results groups; clear analysis-window value and frame unit/help.
- [ ] Export (68–72): useful per-file/combined destination, dimensions, codec, FPS, duration/effects summary; larger aspect-preserving preview, planned files below; bottom-fixed progress/actions; diagnose silent export and verify playable separate/combined output. Suitable supported export metadata without private source paths.

## Execution order

1. Implement full layout and navigation in bounded parallel files; keep shared operations/model boundaries.
2. Run focused model/GTK checks and visually inspect normal/compact layouts. Package a separate UI candidate and notify the user immediately.
3. After visual approval, finish explicitly outstanding functional work and targeted actual-media qualification. Record limitations honestly; no fake controls or claimed acceptance for incomplete behavior.

## Deferred functional decisions/qualification

- Legacy position presets can include zero-speed intervals and are not exactly representable by the bounded speed-node model. Preserve existing playback until an explicit curve edit; explain conversion rather than silently changing timing.
- Disabled hold duration/unit can initially be retained for this session; persisting disabled values needs an explicit model decision.
- Manual lens override must retain known-metadata compatibility checks; unknown metadata must not be presented as a qualified calibration match.
- Export metadata support, export failures, full framing carry-through and copy/paste compatibility require targeted functional checks after the UI checkpoint where not completed alongside it.

## Implementation/check results

The complete revised UI is implemented for the first visual approval checkpoint. Actual GTK normal/compact navigation and screenshots pass; 43 focused checks pass in the final guarded run (layout/navigation, selected pool continuity, copy/paste with retained edits, Timing controls, framing helpers and shared timeline adapters). The first run exposed a minimum-height problem; Timing now scrolls above a fixed bottom timeline. That failure remains in the raw evidence.

Visible changes include every main tab, Import thumbnail/list/size controls, imported-only ordering rows, explicit stage navigation, five Framing sub-tabs and Copy/Paste dialog, rotation slider, independent Warp mesh, lens browsing, Trim/retime/deflicker control grouping, two playback icons and fixed Export progress with larger preview. Existing defaults, colours and timeline canvas height are retained. The scan starts all selected, and only Review sequences confirms membership.

This checkpoint is **UI review**, not completion of every functional requirement. Still open:

- Full corrected Trim endpoint previews and all-effect continuity qualification. Crop settings persist through navigation, but the Trim endpoint pictures still use source previews.
- Manual lens overrides/calibration aspect support. A read-only Panasonic sample has camera/focal data but no standard lens-model tag, and a 16:9 raster rejected by current exact-aspect matching. Browsing is available; incompatible/unknown Apply remains disabled with an explanation.
- Actual-media Play all transitions, performance and synchronized Retime-playhead qualification.
- Reported export failure diagnosis, playable files in both modes and exported metadata. Missing output-folder state now explains itself and the action responds; full export diagnosis remains open.
- Disabled hold-duration persistence beyond the session; exact legacy-to-node preset representation. Existing legacy playback is retained until an explicit edit, then converted with a visible warning.
- CLI/MCP exposure of the new framing-transfer operation (existing adapters use the shared timeline selection change). The reusable transfer operation and GUI transaction are implemented and covered by focused checks.
- Human approval, keyboard/screen-reader/long-content coverage and the user's separate-model code review.

Evidence: `benchmarks/engine/workflow-ui-validation-2026-12-01.json`; screenshots/raw logs under `build-native-workflow-ui/qualification/`. No broad review, full suite, runtime source collection or dependency rebuild was performed. The main implementation plan remains unchanged.

## Installed UI review build

`ui-workflow` is installed. Save and close other Timelapse Maker windows before launching:

```sh
flatpak run --user io.github.reelmesh.PyTimelapseMaker//ui-workflow
```

Installed commit: `f9e3bae05277fb0560ff86f786bf1164f1dd8a4237b637fa4874633219559def`. All 5,188 staged/deployed payload entries match. Fifteen source/style/icon files are bound to the reviewed source hashes. Four installed checks pass: actual normal/compact UI/navigation and copy/paste, source identity, CLI/MCP GUI bridge, and atomic/stale-save protections. Existing branches, foundation default and user settings match before/after. No new native/dependency build.

[Installed evidence](../benchmarks/engine/installed-workflow-ui-validation-2026-12-01.json). Installer: `build-native-workflow-candidate/TimelapseMaker-ui-workflow-2026-12-01.flatpak`. Original source/runtime failures and warnings remain retained in the qualification folders. Next action is the user's visual review; do not resume deeper functionality or M7 collection before that direction.

## Human UI review — Import view icons

Replaced the Import thumbnail/list text tabs with two linked symbolic icon buttons (grid and list), retaining mutually exclusive selection, tooltips and accessible names. No functional scope resumed. The focused GTK workflow/layout check passed, including switching both views; the compact Import screenshot was inspected. Evidence: `build-native-workflow-ui/qualification/import-view-icons-check.xml` and its `pytest-import-view-icons-check` screenshots. This source change is pending inclusion in the next installed UI candidate; the installed `ui-workflow` build is unchanged.


## Subsequent human review

The later agreed review is implemented in [UI review checkpoint](UI_REVIEW_IMPLEMENTATION_2026-12-01.md), with a separate `ui-review` installed candidate. Earlier UI choices above are historical where superseded by that checkpoint. The main implementation plan and unrelated functional work remain untouched/paused.
