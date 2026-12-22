# Timelapse Maker implementation plan

**Plan dated 22 December 2026 · Approved · Baseline `2285734` · Project format 24**

**Make Edit dependable first.** A photographer should be able to change tools and drag a setting without losing the picture, their place or confidence in the result. Prove that on 4592 × 2584 photographs, then extend the workflow from capture through delivery to DaVinci Resolve Free on Linux.

The user approved the ten phases and their review checkpoints. [Phase 0](FOUNDATION.md#phase-0-establish-the-baseline) is authorized and has not started. All work items remain open. Feasibility trials, test-build acceptance and publication decisions remain separate.

## What success looks like

Bring in up to 2,000 photographs from a drawing session. See any gaps and misplaced files before editing. Review suggested corrections for shadows, flicker and camera movement. Inspect questionable frames in a short loop. Adjust framing once for the master and animate a separate portrait crop. Save, reopen and deliver both, plus a matched editing proxy. Reframe the high-resolution master in Resolve alongside voice-over, face-to-camera footage and B-roll.

| Deliverable from one edit | What stays linked | What may change |
|---|---|---|
| 4592 × 2584 master | Selected photos, timing, light and cleanup | Full field of view, chosen master codec |
| Editing proxy | Master composition, frame count, rate, timecode and filename stem | Lower resolution and lighter encoding, separate folder |
| 3840 × 2160 version | Common corrections and timing | Explicit crop or padding, scale and encoding |
| 1080 × 1920 version | Common corrections and timing | Independent animated framing and delivery settings |
| Numbered high-precision photographs | Approved processing decisions | Choose retained photos or output ticks, with a count preview |

The camera frame is slightly taller than 16:9 relative to its width. Show fit, crop or padding explicitly. Never silently stretch the master or let a proxy change composition. A cut, exposure change or retime propagates to linked variants. A portrait framing change affects only that variant. A duplicated **edit** can diverge completely while referencing the same originals.

For landscape work, preserve the gradual change from daylight to night while correcting exposure steps. For long-term construction, expose interrupted captures and irregular intervals while preserving the choice of which days to keep. All three workflows use the same tools with editable presets. Leave multitrack editing, audio mixing, titles, assembly and creative grading in Resolve.

## Phase checklist and approval points

Read the four linked specifications by phase. Each row describes the result to demonstrate to the photographer before moving on. Numbers here refer to this plan, independently of older M-series milestones.

| Phase | Deliverable | Approval demonstration |
|---|---|---|
| [ ] 0 · [Baseline](FOUNDATION.md#phase-0-establish-the-baseline) | Reproducible tests, timings and reference frames | Repeat a broken tool switch or document the exact coverage gap. Record cold and warm behavior on the current build. |
| [ ] 1 · [Safety and correctness](FOUNDATION.md#phase-1-stop-wrong-results-and-protect-work) | Correct frame identity, relink, folder safety, export names and truthful status | Switch between visually distinct clips, move a marked project, cancel a replacement and inspect a mixed export batch. |
| [ ] 2 · [Preview and performance](FOUNDATION.md#phase-2-keep-interaction-responsive) | Responsive adjustments, accurate paused proof and reusable caches | Complete the Edit walkthrough and review the latency and image-quality scorecard. |
| [ ] 3 · [Workspace](WORKSPACE.md#phase-3-make-edit-predictable) | Consistent rail, Inspector, status, controls, layouts and shortcuts | Approve the interactive prototype first. Then complete the same task by pointer and keyboard in an installed build. |
| [ ] 4 · [Project management](WORKSPACE.md#phase-4-keep-projects-editable-across-sessions) | Multiple folders, independent edits, snapshots, recovery and portability | Recover an interrupted session, extend a capture and move a two-folder project without losing edits. |
| [ ] 5 · [Photographic corrections](PROCESSING.md#phase-5-source-fidelity-and-correction) | Camera RAW trial, exposure and colour normalization, stronger stabilization | Compare artwork and sunset details against the originals and a lossless reference. Review crop cost. |
| [ ] 6 · [Analysis and timing](PROCESSING.md#phase-6-review-analysis-and-temporal-processing) | Review loops, graphs, suggested corrections and temporal tools | Find a bad frame, preserve a real brushstroke, retime a gap and inspect a synthesized frame. |
| [ ] 7 · [Output variants](DELIVERY.md#phase-7-outputs-and-conversion) | Independent crops and animation, conversions and qualified encoders | Produce the master and portrait edit above. Change one crop and verify the master remains identical. |
| [ ] 8 · [Queue and Resolve](DELIVERY.md#phase-8-queue-and-editor-integration) | Recoverable jobs, Adaptive scheduling and verified file handoff | Restart an interrupted batch, then import, reframe and switch between original and proxy in Resolve Free on Linux. |
| [ ] 9 · [Release qualification](#phase-9-qualify-the-complete-workflow) | Installed acceptance, documentation, reproducibility and remaining risks | Repeat all three workflows on a clean candidate. Review the support matrix and make a separate release decision. |

**Sequence matters.** Begin with phases 0–2. The first review build should fix the observed failures before adding tools. Phase 3 uses real preview state. Phase 4 establishes the identity needed by variants. Phase 5 establishes trustworthy measurements for Phase 6. Phase 7 uses the resulting frame and time mapping. Phase 8 freezes those decisions into a job. Verify at least one current master in Resolve during Phase 0 if available, so delivery assumptions surface early. If a codec, camera model or algorithm fails qualification, document the failure and usable fallback. Bring the proposed deferral to the checkpoint for approval.

## Decisions to preserve

- **Interaction.** Keep Media, Edit and Deliver, the visual identity, both editing surfaces and a quiet expandable status. Allow layout refinements within the [approved design](../design/workspace/DESIGN.md). Prototype substantial visible changes before coding them. Keep automatic quality with manual override and remembered viewer choices. Support report-only analysis, suggestions with approval by default, and explicitly selected automatic rules.
- **Performance.** Balanced is the default resource profile. Adaptive is the intended export mode after measured safety and responsiveness checks. Until then use Exclusive. In every mode stop and release playback before export, disable Play during preparation and rendering, and never resume it automatically. Background editing works on a new revision. Execution modes do not authorize simultaneous heavy qualification jobs.
- **Delivery.** Separate files remain default. Sequences owns combined mode and order. Keep conversions in Media and Deliver. Resolve Free on Linux must work by files alone. Studio scripting, hardware-specific profiles and interchange fidelity remain conditional. [Blackmagic’s Linux codec tables](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_21_Supported_Codec_List.pdf#page=13) make an actual original-resolution ProRes or DNxHR import a better first acceptance case than assuming H.264 support.
- **Scope.** Every requested family gets a feasibility check. A checkbox for an investigation does not certify its result. Camera models, user hardware beyond the baseline, larger workloads and cross-platform behavior require evidence. Basic photographic controls and preview-only LUTs are candidates within normalization. No grading suite is planned.

## Architecture and compatibility

Keep GTK4/libadwaita and Python for the interface and orchestration. Keep the native C++ worker for high-precision processing and FFmpeg integration. Extract responsibilities from [the window](../../timelapse_maker/app.py) as each change gains tests. Move a measured bottleneck to native code only when the comparison justifies it. Avoid a rewrite or a second rendering implementation.

| Boundary | Contract and change owner |
|---|---|
| Photographs → source record → edit instance | [Project](../../timelapse_maker/project.py) and [verified relink](../../timelapse_maker/relink.py) own identities. Preserve the existing UUID on migration. Keep the immutable source manifest separate from edit decisions and regenerate disposable caches. |
| Edit → output tick | [Shared operations](../../timelapse_maker/operations.py) validate a revision and commit one complete action. [Timeline](../../timelapse_maker/timeline.py) and TimingMap own cuts, holds and retimes. Derive a variant's timing from these rules. Test fractional rates explicitly before timecode export. |
| Tick → image | Preserve source-coordinate guides, existing [framing stage order](../../timelapse_maker/framing_pipeline.py) and [colour management](../COLOR_AND_MEMORY.md). Calculate from originals for final delivery. A display proxy is never a master input. Distinguish tool input, tool output and final proof. |
| Export plan → job → file | [Rendering](../../timelapse_maker/rendering.py) owns validated destinations and publication. A queued snapshot pins source revisions, settings, dependencies and reviewed paths. Refuse changed inputs or stale overwrite permission. Record completed files even on partial cancellation. |
| GUI, CLI and MCP | Use the same session operations, validation, timing and job results. Keep attached GUI and independent headless sessions distinct. Preserve file scope and expected-revision checks. Layout and focus remain interface preferences. |

**Migration and rollback.** Add a format version only for a change that requires one. Preserve all supported readers, reject unknown future versions, and load old projects with neutral defaults. Compare a format 24 fixture containing motion, ramp and colour nodes, markers, cuts, holds and framing through save, reopen and render. Include older representative fixtures. Offer a versioned copy before an incompatible save. Keep recovery, queue records and cache formats independently versioned. Roll back by opening the preserved project copy in the previous build. Never promise that an old reader can open a newer file.

## How to execute the first milestone

1. **Integrator** owns the approved baseline, task queue, window integration and output measurements. Confirm tree equality with the [guarded harness](../DEVELOPMENT_HANDOFF.md), agree frame identity and job snapshot contracts, and record the first Edit walkthrough.
2. **Preview agent** owns the recipe and source fingerprint in `native.py`, `scrub_cache.py` and focused tests. Reproduce the cross-clip and trim collision. The integrator wires the accepted identity into both window lookups.
3. **Project agent** owns `relink.py`, `operations.py`, any required `project.py` changes and focused tests. Prove marker relocation and safe cancellation of a source change.
4. **Delivery agent** owns `export_ui.py`, `rendering.py`, `jobs.py` and focused tests. Verify mixed readiness, changed destinations and late cancellation. Coordinate with the integrator for the window and with the preview owner for backend checks.

During Phase 0, authors write reproduction tests and measurements only. Start fixes after the baseline checkpoint. Give every shared file one writer at a time. Have a different reviewer check each consequential change before integration. Keep a single guarded queue for builds, GUI performance, media, GPU and soak runs. Freeze code, payload, fixtures and scripts during measurement. Follow [AGENTS.md](../../AGENTS.md) and the [handoff](../DEVELOPMENT_HANDOFF.md). Never bypass safeguards or run a broad suite containing deliberate memory-failure cases by default.

**Every checkpoint** includes a small reviewable diff, exact source and payload IDs, targeted test results and skips, wall time and resource comparisons where relevant, visual evidence for UI changes, known limits, rollback steps and updated guidance. Provide a separate installable development candidate at meaningful behavior milestones without replacing the user's working build. Record the user's acceptance or requested revisions before advancing. Estimate later phases from measured work after the baseline. No release date is assumed.

## Phase 9. Qualify the complete workflow

- [ ] **P9.1 · Protect originals and prior work.** Compare input and existing-output inventories before and after malformed files, moved media, permission failures, interrupted saves, cancellation, low-space admission and competing writers. Use test copies and simulated failures. Verify atomic replacement, stale-save rejection, recovery and cleanup. No forced exhaustion.
- [ ] **P9.2 · Verify image and time accuracy.** Test synthetic ramps, motion, colour patches and real approved samples at first, middle, last, cut and hold frames. Require identical frame IDs, order, counts and timing across GUI, CLI and MCP. Compare decoded RGB16 samples exactly for equivalent lossless CPU paths. Declare tolerances per accelerated path and lossy profile before testing. Compare reviewed reference crops at 1:1, including a real-photo detail tile. Repeat the [semantic parity checks](../M6_SEMANTIC_ACCEPTANCE.md).
- [ ] **P9.3 · Qualify the installed build.** Run the Phase 2 scorecard and the combined playback regression on the candidate. Validate an upgrade and fallback from preserved project copies, a missing cache drive, CPU fallback, keyboard-only operation and actual-screen comparison under [display scaling](../design/workspace/DISPLAY_REQUIREMENT.md). Run longer guarded tests only for changed paths or a justified gate. Record unresolved memory growth and observed worst stalls.
- [ ] **P9.4 · Close distribution gaps.** Verify worker linkage, packaged codec and camera capabilities, installed schemas, icons, app ID, licenses, notices, reproducible inputs and remaining [release material gaps](../M7_RELEASE_PREPARATION.md). Update README, user guide, troubleshooting, CLI and MCP examples. Document supported and untested combinations by device, OS, profile and Resolve edition. Obtain a separate publication decision.

## Coverage of the original review

| Review items | Where to check them |
|---|---|
| 01–12 and 15 | P1.1–P1.11, with full preview and cache improvements in P2 |
| 13 · Gaps and appended frames | P4.2 and P6.3. In the earlier five-photo check a sixth photo appeared on a fresh scan while the saved clip retained five. Extend only after review. |
| 14 · Graph discovery and legibility | P3.1, P3.7 and the scaled-screen walkthrough. The HTML prototype’s 25 small-text, 12 spacing and one contrast flags are prompts for GTK validation. |
| 16–18 · Loop, suspect frames and duration | P6.1–P6.3 |
| 19 · Handoff | P5.1 and P7–P8 |
| 20 · Recovery | P4.3–P4.4 |

**Next decision.** Review the Phase 0 scorecard and reproduction evidence before authorizing Phase 1 fixes. See the [development handoff](../DEVELOPMENT_HANDOFF.md) for the current worktree, guarded harness and fresh chat prompt.
