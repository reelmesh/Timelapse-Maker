# Timelapse Maker — development handoff

## Start here · User testing, 26 December 2026

**Pause development for user testing.** The next session starts with the user's feedback on `pipeline-20261226`. Keep that installation available as the comparison build. The user wants to continue preview optimizations later and conserve their weekly token budget. Read this section, [AGENTS.md](../AGENTS.md) and the evidence relevant to the problem they report. The notes dated 20 December and earlier below are historical.

The implementation checkpoint is [`6f6cce2`](https://github.com/reelmesh/Timelapse-Maker/commit/6f6cce20eaaf1a395559b84c3de9a306beda5563) on `codex/approved-plan`. The [approved plan](plan/README.md) was committed at `79ba2af`. The application baseline was `2285734`, version 0.6.0 with project format 24. **Use Save As for an existing project.** This build writes format 26, which the older build cannot read. No release or merge to main is authorized.

The desktop launcher started the new branch. All 136 Python and CSS hashes match the [installed payload record](../benchmarks/engine/pipeline-validation-2026-12-26.json). The final installed checks passed 19 focused cases and all three synthetic Artwork, Landscape and Construction export workflows. Each workflow checked decoded frames against the preview and verified the input photos. Live Resolve import still needs user testing.

### Current installed build

- Launch with **Timelapse Maker** or `flatpak run --user io.github.reelmesh.TimelapseMaker//pipeline-20261226`. The bundle is in `build-native-complete01/build-native-pipeline-20261226/TimelapseMaker-pipeline-20261226.flatpak` in the local worktree. Flatpak commit `9e7e8e9a242e64efdbdfe601ea3141160c17881032a7788eb7d8e9966f48da77` matches the validated isolated installation. See [payload hashes](../benchmarks/engine/pipeline-validation-2026-12-26.json).
- To roll back, save work and close the app. Run `flatpak make-current --user io.github.reelmesh.TimelapseMaker workspace-redesign` and open a preserved format 24 copy. Both installed branches share user data. Do not remove settings, caches or projects when switching.
- Check feedback from real use before further tuning. Cached-step latency, long foreground tests, a clean offline rebuild, complete installed upgrade and rollback testing, live Resolve import, hardware and camera qualifications remain open. The user prioritized a full working build over further automated studies to conserve the weekly budget.

Read [AGENTS.md](../AGENTS.md), the [implementation evidence](plan/PROGRESS.md), [photographic checks](plan/PHOTO_QUALIFICATION.md), [output qualification](plan/OUTPUT_QUALIFICATION.md) and [Resolve handoff](plan/RESOLVE_QUALIFICATION.md). The historical milestones below describe specific old builds. Use the current source, test reports and installed payload digests to identify what was exercised. A result from one snapshot does not automatically cover later code or an untested device.

### Current workflow

- Keep Media, Edit and Deliver focused on preparing high-resolution timelapses for an editor. The primary target is DaVinci Resolve Free on Linux. Separate files are the default. Combined order belongs to Sequences. Preserve the tool rail, Inspector and the original photo files.
- Tool and photo changes share an output clock and invalidate stale work. Balanced is the starting resource profile. Exclusive is the safe delivery default until Adaptive meets the interaction targets. Every mode releases playback before delivery, disables Play and stays paused afterward.
- Sources can have multiple independent edits. A named output can have its own crop, animated framing and format while inheriting corrections and timing. Linked proxies share their parent’s composition, timecode and clock. Persisted jobs retain their settings. Recheck storage, capability, source identity and permissions on restart.
- Shared application operations back the GTK interface, CLI and MCP. Review the [user guide](USER_GUIDE.md), [CLI](CLI.md), [MCP](MCP.md) and [troubleshooting](TROUBLESHOOTING.md) for supported paths and error handling. Camera RAW, optical flow and OpenCV trials are separate from the installable app.

### Resume preview optimization after feedback

1. Reproduce the reported action first. Record the tool sequence, output tick, enabled corrections, preview quality, cache state and whether playback is active. The priority is smooth editing at 4592 × 2584 with up to 2,000 photos. Keep video editing in Resolve.
2. Check edits made while analysis is running. In [Deflicker](../timelapse_maker/deflicker_ui.py) and [Stabilize](../timelapse_maker/app.py), test whether a strength, smoothing or node edit restarts an identical measurement. If reproduced, finish the compatible measurement once and fit only the newest settings. Changed photos, trim, regions, channel requirements and explicit refresh must still invalidate incompatible work. A stale completion must never change pixels, progress or errors.
3. Measure an uncached frame request during a long [analysis pass](../timelapse_maker/deflicker.py). Cancellation while waiting for the decoder and a second cache lookup after acquiring it already work. Yielding the decoder during a running analysis is still an experiment. If splitting passes proves necessary, verify continuity across every boundary, exact measurement parity, cancellation cleanup and unchanged memory limits before adopting it.
4. Start with the [100-photo latency diagnostic](../benchmarks/engine/edit_latency.py). Use the [foreground walkthrough](../benchmarks/engine/edit_workflow.py) for changes that warrant a longer test. Follow the [measurement contract](plan/FOUNDATION.md#measurement-contract) and compare [recorded results](plan/PROGRESS.md#playback-correction-and-storage-checks). Keep draw and compositor presentation timings separate.

One 500-photo repeat measured 69.18 ms p95 for a warm step against a 42 ms target, 95.50 ms for switching tools, 49.35 ms for a crop drag and 55.1 visible crop changes per second. A later run lost foreground focus and recorded no processed-step presentations. Exclude it from performance comparisons. The 2,000-entry playback check presented every scheduled tick for 60 seconds at each of 24 and 30 fps. Avoid repeating that soak unless the change affects playback.

**Fresh-session prompt**

> I'm testing Timelapse Maker `pipeline-20261226`. Read the current section of `docs/DEVELOPMENT_HANDOFF.md` and `AGENTS.md`, check the branch and working tree, and start with my feedback below. Preserve my projects and the working installation. Keep checks focused and updates short. Resume the preview optimizations when I ask.

### Guarded checks

Use one resource-intensive job across the team. The local worktree is `/home/carlosm/.codex/worktrees/ab67/Py-Timelapse-Maker` on `codex/approved-plan`. Inspect the current status first. Here, `build-native-workspace-redesign/qualification/run-tests.py` is an ignored, machine-specific derivative of the harness below. Each measured run uses a **frozen copy** of the source, scripts, schemas and renderer in its own ignored `build-native-*` directory. Run the harness in that copy, using a new task name. A run in the old `6638` checkout will exercise the old application. Verify source and worker hashes, actual app path, XDG storage, SDK, read-only photos and power before interpreting results.

Use focused selections that exclude intentional resource failure. Do not run broad pytest, Meson test, unguarded packaging or native check scripts. The local camera checks need the existing 2 GiB limit, 1,280 MiB high watermark, zero swap, group OOM containment, 1,536 MiB diagnostic stop and the external aggregate RSS, disk, host memory, GPU, power and time guards. The 2,000-entry studies repeat a 115-photo take through read-only links. Never modify originals or flush global caches.

The packaging check uses an isolated Flatpak store. The verified bundle was subsequently installed in the normal user store alongside the older branch. Matching driver libraries in specific local validation runs are disposable diagnostic inputs. They must never be copied into a distributed package.

## Environment and test reference · 20 December 2026

**Where the code is**
- **Repository:** `reelmesh/Timelapse-Maker` (renamed from `Py-Timelapse-Maker`; the old URL redirects). `origin` is already `git@github.com:reelmesh/Timelapse-Maker.git` in every local worktree.
- **Branch:** `main`. [PR #1](https://github.com/reelmesh/Timelapse-Maker/pull/1) (`claude/workspace-redesign`) merged on 17 December as `aab748c`, and `.github/workflows/release.yml` published the source-only pre-release [`v0.6.0`](https://github.com/reelmesh/Timelapse-Maker/releases/tag/v0.6.0). Start new work on a new branch from `main`; `main` is protected by the `native` and `core (ubuntu-24.04)` checks.
- **Harness worktree:** `/home/carlosm/.codex/worktrees/6638/Py-Timelapse-Maker` contains the git-ignored tools and artifacts needed for testing:
  - `build-native-workspace-redesign/`: the renderer candidate, the guarded test harness, harness schemas, `run-dev.sh`, `hang-catch.sh`.
  - `build-native-app-id/`: packaging for the installed build.
  - The harness tests the source of the worktree it sits in. The main checkout `/home/carlosm/Documents/Dev/Py-Timelapse-Maker` is on the old `main` and has none of these tools.
- **Version:** `0.6.0`. The app ID is `io.github.reelmesh.TimelapseMaker`. Projects save as format 24 (24 adds Colour drift nodes, 23 Exposure ramp nodes, 22 Stabilize nodes).

**Running and testing**
- **Installed build:** `flatpak run --user io.github.reelmesh.TimelapseMaker//workspace-redesign`. It holds `main` at `565e947` (20 December), built from the worktree `/home/carlosm/.codex/worktrees/install-main/Py-Timelapse-Maker`. To rebuild: there, `git fetch` and `git checkout --detach origin/main`; `flatpak kill` the app; remove `build-native-app-id/candidate` and `repo`; uninstall the branch; then run `python3 build-native-app-id/qualification/package.py` under the harness lock. This swaps the Python payload and reuses the native renderer, so a change to native code needs the renderer rebuilt first. Its worker is the separately linked candidate, which always loaded the bundled FFmpeg.
- **Bundled FFmpeg:** until `5eaf878` the manifest let meson default `libdir` to `lib64`, so the worker's rpath (`$ORIGIN/../lib64/timelapse-maker/ffmpeg`) missed the FFmpeg installed in `/app/lib/timelapse-maker/ffmpeg`. Every flatpak-builder build of the manifest then loaded the runtime's codecs-extra FFmpeg 8.1.4 instead of the pinned 8.1.3. `-Dlibdir=lib` fixes it, and CI now fails unless `--capabilities` reports the bundled build.
- **From source:** `build-native-workspace-redesign/run-dev.sh` runs the source inside that installed runtime, with the candidate renderer.
- **Tests:** only through the guarded harness.

  ```sh
  python build-native-workspace-redesign/qualification/run-tests.py <new-unique-task-name> tests/<file>.py -q -k "not worker_kernel_limits_and_rss_watchdog and not memory_watchdog_failure_cleans_partial_output and not kernel_oom and not scoped_forced_stop"
  ```

  - Task names must be new.
  - A `session-long-` prefix allows 780 s and runs the 600 s soak; otherwise the limit is 240 s.
  - A `-cuda` name selects the GPU.
  - `compile*` rebuilds native code and needs the target renderer moved aside first.
  - Paths outside `tests/` must be absolute. The harness clears `PYTHONPATH`.
- **CI (`native`):** `packaging/check-native.sh` builds the app with flatpak-builder and runs the full suite inside `flatpak build`: no display, no GPU, no session bus. It passes since 17 December (2700 passed, 303 skipped). The skips are deliberate: GUI tests (no display), NVENC codecs (only with `PTM_TEST_HW_ENCODER=nvenc`), GdkPixbuf users (glycin loaders need `flatpak-spawn`, a session bus and the portal; see the `image_loader` fixture in `tests/conftest.py`) and the M7 source-archive check. Those still need the guarded harness. Scrub-cache manager tests use raw frames, so they run in CI.
- **Harness runtime:** the harness and `run-dev.sh` now run inside `io.github.reelmesh.TimelapseMaker//workspace-redesign`, because the old-ID runtime refuses the new D-Bus name. 125 representative tests pass there. The old-ID versions are kept as `*.old-id`.
- **Safety:** never run `packaging/check-native.sh` or a full suite blindly, never weaken a memory, swap or GPU guard, and run one heavy job at a time (see [AGENTS.md](../AGENTS.md)). The 2 GiB memory scope for the new ID is `~/.config/systemd/user/app-flatpak-io.github.reelmesh.TimelapseMaker-.scope.d/50-memory.conf`.

**Open items**
- **User walkthrough** of the redesign: the Media · Edit · Deliver pages, the clean-up tools ("first version, refine later") and Transform. Compare the actual screens with [design/workspace](design/workspace/DESIGN.md).
- **Old-ID installs:** removed on 17 December at the user's request (11 branches, their Locale extension and remotes). Their local repos under `build-native-*/repo` remain. The old app data (`~/.var/app/io.github.reelmesh.PyTimelapseMaker`: 885 MB of caches and old-schema settings) was moved to the Trash.
- **Known test failures:**
  - `test_m3_formats` real-photo detail tiles (since 4 December).
  - `test_m5_gui` combined playback, which fails about one run in three.
- **Soak headroom:** the heartbeat maximum is 455 ms against a 500 ms limit, and about 0.25 MiB per cycle of residual heap growth is unexplained.
- **Main-loop stalls:** the scrub stalls with Stabilize and several tools (18 December, 3 s in GTK's paint) were the GTK mesh stand-in and retained finished-frame textures. Both are fixed; see [EDIT_PERFORMANCE_PLAN.md](EDIT_PERFORMANCE_PLAN.md) §8 "Scrub stalls". `qualification/test_probe_scrub_stall.py` measures them, and `hang-catch.sh [app-id]` still watches for new stalls. In the 16 December Python dump (`hang-dump-2026-12-16.txt`) the GTK thread is also in C under `Gio.Application.run`, which fits the same cause. The native stacks (`hang-native.txt`) were taken after the stalls had ended.
- **Stabilize sub-timeline** (18 December, `claude/stabilize-graph`): the curve panel shows the analysed camera motion while Stabilize is the tool, with X/Y isolation and motion nodes on the kept path (`stabilize_nodes`, project format 22) ([CLEANUP_TOOLS.md](CLEANUP_TOOLS.md)). Zoom/Rotation curves wait for the Stabilize v2 tracker.
- **Graph cuts and Exposure ramp nodes** (19 December, `claude/graph-trim-cuts` then `claude/ramp-nodes`): every curve-panel graph runs over kept frames with each Trim cut as one Amber line; the Exposure ramp graph seeks and edits exposure nodes (`ramp_nodes`, project format 23). Deflicker has no nodes, at the user's request ([CLEANUP_TOOLS.md](CLEANUP_TOOLS.md)).
- **Graph toolbars, progress bars and the Colour drift graph** (19–20 December, [PR #10](https://github.com/reelmesh/Timelapse-Maker/pull/10) then [PR #11](https://github.com/reelmesh/Timelapse-Maker/pull/11)):
  - Every graph except Deflicker has editable nodes. Node controls (node type, previous/next, Add/Delete) sit in a toolbar above the graph, as on Stabilize.
  - Every tool that waits on proxies or analysis shows the blue Inspector progress bar. No Inspector bar ever drew its fill: `progressbar progress` needs a `min-height` in `workspace.css`.
  - Colour drift has its own graph with nodes (`color_drift_nodes`, project format 24, ±2 stops red−blue). It draws Before/After colour strips and warm/cool shading against the corrected trend, scrubs before the analysis finishes, and shows "Analysing colour balance" progress.
  - GTK pitfall: a graph moved out of an insensitive editor into the curve panel kept the inherited insensitive state (`get_sensitive()` true, `is_sensitive()` false), so it ignored all input. `app.py` toggles its sensitivity after the move.
  - The installed build has these changes; the user has not yet walked through them.
- **Edit performance:** the remaining items are in [EDIT_PERFORMANCE_PLAN.md](EDIT_PERFORMANCE_PLAN.md) §8. Examples: animated Pan & Zoom and per-piece Transform in finished frames, and prefetching finished JPEGs.
- **Release gates** ([M7](M7_RELEASE_PREPARATION.md)): clean reproducible build, complete GPL dependency source (needed before any binary is published), human acceptance.
- **Platforms:** CI is Linux only. Windows and macOS are far off; the failures to fix when porting are in [PORTABILITY.md](PORTABILITY.md). AMD is untested.

Active user-directed work (4 December): the approved [Media · Edit · Deliver workspace redesign](WORKSPACE_REDESIGN.md) on branch `claude/workspace-redesign`, from `codex/ui-polish` at 2da11db. Slice 1 adds the window shell, design-system stylesheet, two-tone icons, and the Interface scale and Icons preferences. Page contents are unchanged until slices 2–4. Since then (15–17 December, committed together as one checkpoint on 17 December at the user's request): timeline markers and snapping, Retime/Deflicker graph playheads (project format 19), and the Transform tool with per-piece overrides (project format 20, [TRANSFORM.md](TRANSFORM.md)). The renderer and `timelapse-cuda.so` were rebuilt for `--geometry-pieces`; HIP is not covered. `test_m5_gui.py::test_combined_playback_crosses_holds_cuts_and_wraps…` fails about one run in three with both the old and the new renderer. The `codex/ui-polish` walkthrough below is still pending. 16 December: first version of the clean-up tools (Exposure ramp, Colour drift, Spots, Stabilize, Denoise) and the Deliver page's Editor-ready check, project format 21, new renderer flags. See [CLEANUP_TOOLS.md](CLEANUP_TOOLS.md). The user's previous renderer is kept as `build-native-workspace-redesign/candidate/files/bin/timelapse-render.pre-cleanup`. Later on 16 December: the Edit performance plan ([EDIT_PERFORMANCE_PLAN.md](EDIT_PERFORMANCE_PLAN.md)) phases 0–1 and the first phase 2 slice. Finished viewer frames come from native render-cache windows (reduced decode with the per-frame stack, CPU or CUDA); see §8 there for what is covered, measured and still open. Phases 3 and 4 (first slice) followed the same day: render cues, computed budgets (`resources.py`), the hardware policy (`hardware.py`, `--diagnose`), `processing-backend` defaulting to Automatic, and the one-click GPU safety limit. The harness schema in `qualification/schemas` was recompiled for the new keys. Renderer and CUDA module rebuilt; the previous ones are kept as `timelapse-render.pre-phase2` and `*.pre-phase2` under `candidate/files/lib/timelapse-maker`. Phase 4 was finished the same day (GPU→CPU retry, low-priority background rendering that pauses on battery and memory pressure), and VA-API preview decoding was added: the bundled FFmpeg is rebuilt with `--enable-vaapi --enable-hwaccel=mjpeg_vaapi` and `hwdownload` (`packaging/native-dependencies.json`; the previous libraries are kept as `candidate/files/lib/timelapse-maker/ffmpeg.pre-vaapi`, the previous renderer as `timelapse-render.pre-vaapi`). Stills and thumbnails now go through one long-lived CPU preview worker (`runner.StillRunner`, [GPU_PREVIEW_WORKER.md](GPU_PREVIEW_WORKER.md)). Viewer stills arrive as one 8-bit display frame instead of a 16-bit PNG (about half the time per still; the previous renderer is kept as `timelapse-render.pre-display`); background cache builds yield the decode lock to stills. The 600 s `test_long_lived_gui_mcp_workspace_cycles` soak passes again (61 cycles, settled RSS growth 41.7 MiB of 64, heartbeat max 455 ms of 500). It had failed because each Import-card teardown leaked the card: its `notify::active` closure held the card in a cycle through GTK; teardown now disconnects it. The remaining early growth is `TimelineEditor._tiles` filling to its 96-tile cap (~15 MB). The fd bound now compares checkpoint floors, since a checkpoint taken mid-render holds ~14 extra pipes. `qualification/test_soak_probe.py` reruns the soak with per-checkpoint heap, mapping, fd and surviving-object diagnostics (it slows the GTK thread, so its heartbeat check fails). `test_m3_formats` real-photo detail tiles have failed since 4 December.

Active user-directed checkpoint (2 December): [UI polish and workflow features](UI_POLISH_2026-12-02.md) on branch `codex/ui-polish` (from tag `pre-ui-polish-2026-12-02`): token stylesheet, rebuilt Preferences, readable export names shared by GUI/CLI/MCP, Before view, overlay guides, edit markers, deflicker auto-analysis, keyboard shortcuts. Not yet installed or walked through by the user. GUI tests updated to the current workflow (152 guarded GUI + 347 fast checks pass, in three memory-guarded batches); four app bugs they exposed are fixed. Installed separately as `ui-features` (default unchanged). Lens correction now matches darktable/Lensfun (interpolation, vignetting, colour fringing, strengths, auto scale, auto-detection): [lens parity notes](M4_LENS_DARKTABLE_PARITY_2026-12-02.md). Exports can run Lens/Straighten/Warp geometry on CUDA with *Automatic* or *NVIDIA CUDA* as the processing backend; this is about 5× faster end to end with all lens corrections, with ±1-code parity against the CPU: [CUDA geometry](CUDA_GEOMETRY_2026-12-03.md). Next: user walkthrough. A read-only [code audit of this branch](CODE_AUDIT_2026-12-02.md) listed 5 must-fix items, now fixed and installed in `ui-features`; should-fix items 6–20 remain. The former `test_lens_native.py::test_lens_reference_motion_preview_and_hold[0.12-True]` failure was a stale reference (Warp before Pan & Zoom); it now follows the approved Lens → Crop → Straighten → Pan & Zoom → Warp chain and passes.

Previous checkpoint (1 December): the compact UI was approved; [Functional workflow corrections](FUNCTIONAL_FIXES_2026-12-01.md) are now installed separately as `functional-fixes`. 188 targeted source checks and eight installed GUI/CLI/MCP/export/save checks pass. Corrected Trim, lens metadata/manual profiles, End Hold persistence, graph-backed presets, framing transfer and export metadata/error reporting are included. Schema 15 loads older projects, but older builds cannot reopen newly saved files. Main plan, prior installed builds and user settings remain unchanged; foundation remains default. Next: user functional testing. Further UI polish and M7 collection remain paused; M3 limitations remain documented.

Previous UI checkpoint: [UI consistency polish](UI_POLISH_2026-11-30.md) and human testing take priority. M7 dependency-source collection is paused at [batch 7](M7_GIT_HISTORY_BATCH_7.md); retain its evidence and unresolved gaps, and establish distribution requirements before resuming. The first focused GTK spacing/alignment pass is installed as `ui-polish`; six source checks and four installed GUI/CLI/MCP/save-protection checks pass. Previous builds and user settings are preserved; foundation remains default. Next: the user’s hands-on walkthrough of the polished candidate. Shared GUI/CLI/MCP operations, atomic/stale saves and [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain preserved; human and release acceptance are still open.

Current audit follow-up: [Installed audit build](AUDIT_INSTALLED_BUILD.md) updates only `m6-qualification` with findings 1–20 fixes; **10 targeted installed smoke checks pass**, including actual GUI/CLI/MCP, atomic/stale-save protections, native percent-path playback/export and Main 10 NVENC. Foundation remains unchanged/default. Installed commit: `f801d69f06386c408ead7d0d468cd8e658c15a56214b772dfb9dbc8b96966ccc`. Existing [M3 limitations](M3_FORMAT_STORAGE_SESSION.md), scratch/durability, broader hardware/platform and human/release gates remain open.

Current M6 slice: [NVIDIA hardware encoding](M6_HARDWARE_ENCODING.md) passes **48 distinct guarded checks** on the Quadro RTX 3000/620.70.06 driver. Explicit H.264 High, HEVC Main and Main 10 NVENC profiles share GUI/CLI/MCP controls, CQ quality, preflight and bounded containment; failures/cancellation preserve existing outputs. The separate `m6-qualification` branch is updated; foundation remains unchanged/default. Small-sample speed/size/quality/memory results are recorded without a universal speed claim. Broader devices/platforms, GPU-processing-plus-encoding, human/M7 acceptance and [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open. Broad review stays with the user’s other model; no public release or push.

The preceding M4 slice: [Lens Correction](M4_LENS.md) adds schema-**14** portable calibrated profiles and independent manual distortion through shared GUI/CLI/MCP operations. Profiles require exact compatible camera/lens/focal/crop/aspect metadata; missing matches stay unresolved. **707 focused checks and 76 additional distinct guarded checks pass.** Installation and release artifacts are unchanged; [M3 limitations](M3_FORMAT_STORAGE_SESSION.md) remain open.

The preceding [Warp source gate](M4_WARP.md) passed **626 focused checks and 49 additional distinct guarded checks** with pinned smooth fields, retained cell-grid edits and composed CPU RGB16 rendering.

The preceding [Straighten/perspective/Flip source gate](M4_STRAIGHTEN.md) passed **537 focused and 33 distinct guarded checks**. Its schema-12 model, original-source guides and corrected-canvas composition remain part of the current schema-14 project.

The preceding [Pan & Zoom gate](M4_PAN_ZOOM.md) passed **457 focused checks and fourteen distinct guarded checks**, plus a repeated four-case GUI follow-up after the typed-entry fix. It is closed at source level; the follow-up does not add four distinct checks or imply installation.

The [M4 crop continuation](M4_CROP.md) implements ratio-locked drawing/resizing and numeric edits, four social ratios, and independent saved crop presets with removal Undo across GUI, CLI and MCP. Schema **10** preserves locks while migrating versions 1–9 and retaining clip/source identity. **324 focused checks and ten distinct guarded GUI/media/protocol checks pass**, including exact 16-bit crop pixels, separate/combined adapter parity, pending numeric Save and three-size real-photo layouts. Evidence: `benchmarks/engine/m4-crop-validation-2026-11-28.json`. Native and installed builds are unchanged; older builds cannot open schema-10 saves. This is the earlier Crop acceptance record; the current Lens slice is described above. Remaining M3 visual, format/storage, duration and native limitations stay documented in [M3 scope](M3_FORMAT_STORAGE_SESSION.md); proceeding with M4 does not close that gate.

Prepared 28 November 2026 for a new development chat. This document describes the current source and qualified local application, preserves the user's decisions, and gives the next team a concrete starting point. **Agent implementation work is required:** read the root [AGENTS.md](../AGENTS.md), not just the historical conversation.

## 28 November continuation — shared operations, CLI and local MCP

Development continues in `/home/carlosm/.codex/worktrees/6638/Py-Timelapse-Maker`, branch `codex/shared-operations`, based on handoff commit `e0c8296`. Check `git status` for the continuation changes; the checkpoint and installed-artifact identifiers below describe the inherited baseline.

The first M2 slice now extracts scanning, editor snapshots, guarded project saves and sequential export into `operations.py` and `rendering.py`. The GUI uses these operations. `ProjectSession` adds monotonic revision checks; undo retains at most 100 snapshots. The subsequent schema-**8** slice persists UUID clip identities, migrates schemas 1–7 and retains offline/deselected clips even after their final override is reset. File fingerprints and cooperating Linux writer locks reject stale saves. The GUI asks before replacing exports; native and fallback publication preserve existing files on failure/cancellation. Cropped export requires the native bounds checks.

The initial [CLI](CLI.md) exposes scan/create/inspect/edit/validate/render, JSON results, explicit overwrite and Ctrl+C cancellation, with no GTK import for headless commands. The [local MCP adapter](MCP.md) now adds scoped long-lived sessions, revision-checked atomic edits, scan/save/relink/history, cancellable render jobs and source/output frame inspection. It uses the official optional SDK over stdio; it is independent of a running GUI. At this checkpoint durable clip identity was implemented; the later M2 acceptance result below closes the source-level semantic/parity gate. Full operation coverage remains an incremental obligation through M6; cross-platform file locking remains portability work. See [shared operation scope and validation](SHARED_OPERATIONS.md). MCP qualification passes 300 focused regression checks, six SDK protocol checks and three guarded native checks, including real client/server rendering, RGB48 preview parity and cancellation preserving an existing output. The native worker and installed Flatpak are unchanged. This source change does not update the installed Flatpak or publish a release.

The identity continuation passes 331 focused regressions and six SDK protocol checks; three guarded native/Wayland checks also pass; evidence is in `benchmarks/engine/identity-validation-2026-11-28.json`. Its source remains uninstalled. See [identity behavior and compatibility](SHARED_OPERATIONS.md#schema-8-identity-continuation--28-november-2026).

The standalone preflight continuation adds CLI `validate` and MCP `render_validate` through the same export checks, returning planned paths without rendering. Its results explicitly name unchecked full-source decoding, Deflicker analysis/reference bounds and final destination capacity. 351 focused regressions, six SDK tests and five guarded native workflows pass. See [scope and current conventions](SHARED_OPERATIONS.md#standalone-native-preflight-and-m2-conventions--28-november-2026); no installed app or native algorithm changed.

The [orientation continuation](SHARED_OPERATIONS.md#stored-raster-orientation-parity--28-november-2026) preserves stored-raster pixels and saved crop coordinates across native preview/export and fallback. It removes orientation metadata from prepared native frames and normalizes fallback input orientation before decoding, including mixed-tag sequences. All eight EXIF orientations pass on synthetic JPEG, TIFF, PNG and still WebP. **362 focused regressions and 50 guarded native/media checks pass**, including real MCP render/preview/cancel and existing color checks; native color assertions pass too. Evidence: `benchmarks/engine/orientation-validation-2026-11-28.json`. The candidate native binary changed and was compiled locally; the installed Flatpak remains unchanged. Its remaining M2 acceptance work is completed in the continuation below.

The [M2 acceptance continuation](M2_ACCEPTANCE.md) now passes the **Linux/CPU source-level gate**: 368 focused regressions, four guarded media/preflight checks (including six separate/combined exports across GUI callbacks, CLI subprocess and real MCP), and six SDK protocol checks. It adds complete-edit/offline/conflict, one-drag undo and immutable-job acceptance without production changes. The first isolated protocol run lost a test dependency path; the unchanged suite passes in the host environment, with both reports retained. Requirement mapping and remaining milestone boundaries are explicit in the acceptance document; provenance is `benchmarks/engine/m2-validation-2026-11-28.json`. Next: **M3 verified relinking/workspace recovery**. This is not fresh visible-GUI, installed-release or hardware/platform acceptance.

The [M3 verified relink continuation](VERIFIED_RELINK.md) adds schema-9 source identity, off-thread GUI candidate review/recheck and matching CLI/MCP operations. Only chosen complete candidates apply as one undo step; partial/unverified clips retain their references and edits. Ordinary scans keep incomplete recorded sequences offline instead of registering fragments. Existing schemas 1–8 remain readable, schema-8 IDs are preserved, and new saves are incompatible with older builds. Already-offline legacy projects without baselines cannot be verified. 405 focused checks, ten distinct guarded GUI/media checks and six MCP protocol checks pass, including actual GUI recovery/undo/redo, three-size dialog checks and real CLI/MCP/native pixel recovery; final evidence is in `benchmarks/engine/relink-validation-2026-11-28.json`. The source is uninstalled. Next within M3: richer inspector metadata, viewer Fit/zoom/pan, remaining workspace states and broader recovery/user acceptance.

The [M3 inspector/viewer continuation](M3_WORKSPACE.md) adds bounded off-thread capture/color/type-specific metadata, Fit/zoom/pan and native 1:1 source tiles, shared CLI/MCP metadata and source-region inspection, and recovery fixes for New and viewing excluded clips. **459 focused checks, nine guarded GUI/media workflows and six MCP protocol checks pass**, including original-pixel parity, three-size layouts, dirty/offline Save As/reopen and playback/export regressions. Evidence: `benchmarks/engine/inspector-validation-2026-11-28.json`. At that checkpoint, source remained uninstalled and real-photo browsing, storage/format coverage and user visual acceptance remained open; see the continuation below.

The [M3 real-photo acceptance continuation](M3_REAL_PHOTO_ACCEPTANCE.md) covers all **11,023 supplied MPO/JPEG headers and navigation indices across 19 sequences**, 57 settled/render-submitted source samples, brief real playback and copied-media recovery through GUI, CLI and real MCP. **251 focused regressions and seven distinct guarded checks pass** (five real-photo checks plus two viewer regressions). Acceptance fixed shared relink-root inference that could import rejected candidates on reopen, and GTK snapshot label mutation that hid Source controls. Originals and the installed application are unchanged. Evidence: `benchmarks/engine/m3-real-photo-validation-2026-11-28.json`. M3 remains open for other real formats/storage, longer sessions and user visual acceptance; this is not a fresh full-catalog pixel/export or installed-release qualification.

The [M3 format/storage/session continuation](M3_FORMAT_STORAGE_SESSION.md) adds **251 focused regressions and four distinct guarded acceptance checks**. Eight copied/photo-derived format variants decode with GUI/CLI/MCP pixel parity; BigTIFF metadata reads but native pixel decoding remains unsupported. Actual local permission-denied/missing-parent saves preserve prior state, and Unicode/offline/split-folder recovery matches across adapters. A **605.8-second GUI/standalone MCP session completes 75 edit/play/inspect/save/reopen cycles** with bounded settled retention. The GUI now clears stale basic inspector details after failed previews. Evidence: `benchmarks/engine/m3-matrix-validation-2026-11-28.json`. User visual acceptance, camera-native alternate formats, physical removable/network storage and longer-duration qualification remain explicit boundaries. The native candidate and installed application are unchanged; malformed dimensions still have a misleading native memory-budget diagnostic.

## 1. Start with the correct revision and environment

**Release 0.6.0 (17 December 2026).** The user chose a source-only pre-release, tagged after PR #1 merges. `.github/workflows/release.yml` creates `v<VERSION>` from `docs/RELEASE_NOTES_<VERSION>.md` on the first push to `main` that has notes and no tag. No binary is attached until the dependency-source gate closes. For the next release, bump `VERSION` and add its notes.

**App ID change (17 December 2026).** The application, GSettings schema, desktop file, AppStream metadata, icon and manifest are now `io.github.reelmesh.TimelapseMaker`, matching the repository rename to `reelmesh/Timelapse-Maker`. The user approved cutting existing installs. This branch is installed as `io.github.reelmesh.TimelapseMaker//workspace-redesign`. Commit `bcd92716…`, from git `394e710`, built by `build-native-app-id/qualification/package.py`:
- It takes `build-native-workspace-redesign/candidate` with its current renderer, replaces the Python package with git HEAD, renames every app-ID file and recompiles the schemas.
- It installs from `build-native-app-id/repo`.
- The deployed payload matches hash for hash.
- Checked: CLI, `--diagnose` (CUDA ok, VA-API preview decode, 2 GiB cgroup) and a 12 s GUI launch with no errors.

Run it with `flatpak run --user io.github.reelmesh.TimelapseMaker//workspace-redesign`. The memory drop-in was copied to `~/.config/systemd/user/app-flatpak-io.github.reelmesh.TimelapseMaker-.scope.d/50-memory.conf`.

The 11 older branches under the old ID were uninstalled later the same day. Dated records keep the old ID. The harness and `run-dev.sh` moved to the new runtime; see "Start here". The harness and `run-dev.sh` load schemas from `build-native-workspace-redesign/qualification/schemas`; recompile them with `glib-compile-schemas` after schema changes. Settings saved under the old schema path are not migrated.

| Item | Current handoff baseline |
| --- | --- |
| Current working directory | `/home/carlosm/.codex/worktrees/6638/Py-Timelapse-Maker` |
| Inherited qualification workspace | `/home/carlosm/.codex/worktrees/9ea7/Py-Timelapse-Maker` (runtime/test artifacts; not the continuation source) |
| Current branch | `claude/workspace-redesign` (PR #1 into `main`); historically `codex/shared-operations` |
| Complete development checkpoint | `100bdb1ce110b2b2ffedd44bf26a6e716eddd049` — `Checkpoint native engine and approved workflow development` |
| Older source base | `8381d6b89a783b3d9f68f5d2aa4f8471e89fc58d`; this predates most modern development |
| Remote | `git@github.com:reelmesh/Timelapse-Maker.git` |
| Main working tree | `/home/carlosm/Documents/Dev/Py-Timelapse-Maker`, last inspected on `main` at `61c5e92`; it is not the current development checkout |
| Installed development app | Flatpak `io.github.reelmesh.TimelapseMaker//workspace-redesign` (the old-ID branches were uninstalled on 17 December) |
| Installed Flatpak commit | `bcd927169b9ffc122dfe2d9c51719272db47d98a6530743c1971e3cca289ce11` (the old `foundation` was `95857d61…`) |
| Advertised version string | `0.6.0` (source-only pre-release) |
| Desktop/hardware used for qualification | Nobara Linux, Wayland, NVIDIA Quadro RTX 3000; driver recorded as `620.70.06` |

The development checkpoint commits **257 changed/new files**, including native source, the modern GUI, tests, design references, packaging, benchmark tools and validation records. Before it, 25 tracked files were modified and 232 files were untracked. The user's request to commit the work has now resolved that source-preservation risk. The following documentation commit adds this handoff, explicit agent instructions and entry-point links; find it with `git log -1 -- docs/DEVELOPMENT_HANDOFF.md`.

Use the current worktree for the easiest continuation. A new checkout must include the checkpoint **and the subsequent handoff commit**; checking out the old HEAD or `main` will not reproduce the application. Local commits are not a published release. Recheck Git status and revision before editing because later chats may advance them.

The Git commit and Flatpak commit are different identifiers for different artifacts. `build-native-foundation/app` is mutable staging, not proof of what is installed. The tracked `TimelapseMaker-0.5.1.flatpak` is an older, unchanged bundle. Do not install it expecting the new UI or native engine.

Useful initial read-only commands:

```sh
cd /home/carlosm/.codex/worktrees/6638/Py-Timelapse-Maker
git status --short
git log -3 --oneline
gh pr view 1 -R reelmesh/Timelapse-Maker
flatpak info --user --show-commit io.github.reelmesh.TimelapseMaker//workspace-redesign
```

To open the qualified development application in an appropriate Wayland session:

```sh
flatpak run --user io.github.reelmesh.TimelapseMaker//workspace-redesign
```

Do not open a second instance during a resource qualification unless the scenario explicitly calls for it.

## 2. Product intent and decisions that must survive the handoff

The user is a visual artist and uses DaVinci Resolve. They want a modern, visually coherent **timelapse application**, inspired by useful editing conventions, not a direct Resolve layout copy or a general editing/grading suite. Showing a design or actual screenshot is often more useful to them than describing a layout. They have repeatedly required implementation to match approved mock-ups before adding more unrelated features.

The agreed workflow is **Import → Sequences → Framing → Timing → Export**. Project opening/saving and Preferences use compact icons near Export. Keep workflow tabs centered, the small lime camera/clock identity vertically centered with the agreed spacing, and the preview/framing area central. The user rejected the old bars logo and prominent downward-arrow styling on inputs/selectors. Approved compact list-icon selectors and ordinary numeric controls are the current direction.

Important behavioral decisions:

- Viewing a sequence and including it in export are independent actions. Per-clip edits survive selection changes.
- **Separate output files are the default.** Combined mode and sequence order belong to Sequences. Export inherits them; do not add a competing mode switch there.
- Combined export already works. A combined interactive preview/timeline is a separate unfinished feature.
- **Export is the final processing step.** Pause playback, release preview resources, disable Play throughout preparation/rendering, and do not autoplay after completion/cancellation/failure. Concurrent playback/export is explicitly not a product goal.
- Edits compose non-destructively. Trim defines the source interval; Retime maps that interval; Deflicker and framing must preserve other edits; final holds retain the final moving image/framing.
- Crop presets should include useful/social ratios and saved user presets, visibly separated, with removal and Undo. Export presets already have their own completed delivery-only workflow.
- Framing guides remain visually thin with more generous invisible hit areas. Viewer zoom must never change source-coordinate edits.
- Keep the Framing title/tool group centered and the manual-preview label aligned to the output image's right edge. Timelines default to Fit all, with zoom and scrolling available for detail.
- Warp needs custom horizontal/vertical **cell** counts, including 2×2, plus separate Influence and Diffusion controls, pinned edges and Reset. The desired effect is smooth correction, not sharp creases following the visible mesh.
- Straighten includes horizon guides and two-line/four-corner perspective correction. Flip belongs after Clear Guides with a separator, not a separate bulky section.
- Lens Correction needs compatible profile selection, camera/focal information where available, an explicit manual-distortion enable switch and an independent grid toggle. Do not guess a profile from insufficient metadata.
- Retime uses editable nodes with per-node handle behavior, not only a global smooth/linear curve toggle. Its core/editor are implemented.
- Missing media must allow a native system folder chooser and offline continuation without discarding edits. Verified candidate matching and ambiguity review are implemented; large-catalog and real-media acceptance remain open.
- The full application must eventually expose the same meaningful operations through GUI, a user-facing CLI and local MCP, including visual inspection/results for agents. Internal worker arguments do not satisfy this requirement.
- Linux GUI is Wayland-only. Windows/macOS ports are later goals and use their native display systems. Both NVIDIA CUDA and AMD HIP are desired; AMD execution remains unqualified until real hardware is available.
- Preserve full-resolution processing, high-bit-depth intermediates and bounded resource usage. The user experienced a memory-pressure application termination and explicitly rejected weak safeguards or quality shortcuts.
- Learn from HandBrake's architecture where useful; no HandBrake code import was requested. See [the reference notes](HANDBRAKE_REFERENCE.md).

RAW development, HDR/float processing, audio, multitrack compositing, a black-and-white effect and remote rendering are outside the first complete release boundary recorded in the plan. Do not quietly expand that scope.

## 3. Authoritative designs and how to review a UI slice

Read [the design index](design/README.md), [design manifest](design/manifest.json), and the relevant interaction requirements in [WORKFLOW_ROADMAP.md](WORKFLOW_ROADMAP.md). The 17 canonical PNGs are **approved designs**, not proof that their features are implemented.

| Workflow | Approved references |
| --- | --- |
| Import | [Empty](design/import-empty.png), [scanned](design/import-scanned.png), [maximized](design/import-maximized.png) |
| Sequences and details | [Manager](design/sequences.png), [frame inspector](design/frame-inspector.png) |
| Framing | [Crop](design/crop.png), [Pan & Zoom](design/pan-zoom.png), [Straighten](design/straighten.png), [Warp](design/warp.png), [Lens](design/lens.png) |
| Timing | [Trim](design/trim.png), [Retime](design/retime.png), [Deflicker](design/deflicker.png) |
| Export and settings | [Export](design/export.png), [Preferences](design/preferences.png) |
| Projects and recovery | [Project menu](design/project.png), [Relink](design/relink.png) |

Actual implementation captures are named `implemented-*` under `docs/design/`, with additional Trim/Retime captures in their ignored qualification directories. Keep those distinct from the designs. A screenshot comparison can demonstrate an implemented layout; it does not by itself establish the user's final acceptance.

Original interactive studies remain under:

```text
/home/carlosm/.codex/visualizations/2026/10/10/01a126d6-a77d-7562-bf89-ca85fedd2110/
```

Useful paths beneath that root include `framing-review/Crop.html`, `framing-review/Pan and Zoom.html`, `framing-review/Straighten.html`, `framing-review/perspective.html`, `framing-review/warp.html`, `retime-handles/Retime widescreen.html`, `export-review/export.html`, `preferences-review/preferences.html`, `project-review/project.html` and `project-review/relink.html`. Their JavaScript demonstrates interactions; it is not the production image-processing algorithm. The manifest identifies original assets and hashes. Later user decisions override older static details, especially Warp grids, Retime handles and Export/top-bar layout.

For each visible slice, compare the actual app at normal, compact and maximized sizes. Include empty/loading/error/offline states where relevant, keyboard/focus behavior and the complete edit → save → reopen path. Do not rebuild an arbitrary layout from a verbal summary when an approved design exists.

## 4. Implemented versus unfinished

| Area | Current source implements | Remaining work / limitations |
| --- | --- | --- |
| Import | First-open state, folder chooser/drop, asynchronous cancellable scanning, folder summaries, scrollable virtualized cards and responsive columns | Broader real-format/storage acceptance and all remaining visual states |
| Sequences | Independent active/included clip state, virtualized cards and clip picker, filmstrip, separate/combined mode, ordered selection controls | Combined editing timeline/preview; broader real-media browsing acceptance |
| File inspector | Shared bounded header metadata for JPEG/MPO, PNG, TIFF/BigTIFF and WebP; capture/color/profile/depth and type-specific fields; scrollable optional details | Broader real-format acceptance; declarations/counts do not imply processing or multipage/animation editing support |
| Framing | **Crop/Pan & Zoom/Straighten:** accepted source slices with retained edits, output-clock motion and correction. **Warp:** accepted full-canvas mesh editing. **Lens:** schema-14 explicit compatible profiles and independent manual distortion through shared GUI/CLI/MCP operations | [Lens source acceptance passes](M4_LENS.md); M5 timeline source acceptance also passes; user visual acceptance remains open |
| Trim | Inclusive endpoints, endpoint previews, direct timeline guides, numeric fields, end hold, timeline zoom/scroll/Fit | Broader final acceptance; combined timeline integration |
| Retime | Shared time map, speed nodes, Auto/Straight/Linked/Split Bézier handles, numeric editing, persistence, native preview/export parity | Combined timeline and broader visual/artistic acceptance; do not replace it with prototype-only curves |
| Deflicker | Per-clip enable, reference-area selection, bounded graph, strength/window, bypass/comparison, disk-backed analysis/correction, saved projects and export integration | Broader real-world artistic, source/profile and hardware qualification |
| Playback | Native stills/thumbnails, bounded windowed disk cache, prefetch, loop handling, sparse Retime preparation, retained CUDA worker and resource release | Uninterrupted presentation under all desktop activity is not established; [combined preview/timeline](M5_TIMELINES.md) passes source acceptance; calibrated display agreement remains open |
| Export | Approved two-column composition, format-compatible codec choices, actual profile/bit-depth labels, CRF where applicable, resolution/destination/names, progress/log/cancel, presets, separate/combined output | Additional profiles and separately qualified hardware encoding; full CLI/MCP coverage |
| Export presets | ProRes master/MP4 sharing, saved presets, explicit Update, removal/Undo, modified-state indication | Preserve delivery-only semantics; switching presets must not overwrite destination, naming or creative edits |
| Preferences | Small General dialog with three persisted toggles: restore folders, hardware meters, canvas overlay | Full approved screen and meaningful viewer/default/resource/cache/backend settings wired to real jobs |
| Projects | New/Open/Save/Save As, dirty-change protection, bounded undo/redo, asynchronous save/load, schema migrations, per-clip state, session revisions and guarded file writes | Connected GUI automation and broader recovery/workspace acceptance |
| Relink | Native folder chooser, complete/partial/ambiguous review against schema-9 source records, explicit rechecked choices, one-step undo and offline continuation across GUI/CLI/MCP | Already-offline legacy projects without baselines; large ambiguous catalogs, real-media recovery and user acceptance |
| CLI/MCP | Shared sessions/scanning/export; scan/create/inspect/edit/render CLI; local stdio MCP with scoped sessions, atomic edits, jobs and RGB48 frame previews; shared crop preset CRUD/Undo | GUI attachment, preset automation and CPU semantic coverage pass; installed x86_64/Python 3.14 SDK/bridge now qualified on the separate M6 branch |
| Native engine | Direct FFmpeg-library rendering/preflight, managed SDR, high-bit-depth paths, CPU/CUDA processing, combined outputs and resource enforcement | AMD hardware, broader formats/profiles/devices, portable distribution and non-Linux runtime qualification |

The current source project schema is **14**. The separate installed `m6-qualification` branch supports it; the unchanged foundation/default build cannot open new schema-14 saves. Preserve older project copies with Save As when switching builds. Older paragraphs mentioning schema 6, generated-proxy Timing, pending Deflicker, a vertical Export screen or “next improve cold Deflicker” are chronological evidence, not the current state. `IMPLEMENTATION_PLAN_0_5.md` is explicitly historical. `IMPLEMENTATION_PLAN.md` remains the milestone dependency plan; its current execution checkpoint and immediate-next-work section are reconciled with this table. Older dated performance paragraphs remain historical evidence.

## 5. Source architecture and integration boundaries

| File/module | Responsibility and guidance |
| --- | --- |
| [engine.py](../timelapse_maker/engine.py) | Frozen sequence/render settings, validators, scanning, codec/output planning and `TimingMap`. Reuse these semantics in all adapters. |
| [project.py](../timelapse_maker/project.py) | Immutable project/crop/timing/motion/geometry/reference state, schema-14 JSON with source identity, crop locks, Pan & Zoom, Straighten, Warp and Lens, migrations, history and atomic save. One agent owns schema changes at a time. |
| [relink.py](../timelapse_maker/relink.py), [relink_ui.py](../timelapse_maker/relink_ui.py) | Shared baseline capture/candidate verification/rechecked apply and virtualized GTK review. |
| [app.py](../timelapse_maker/app.py) | GTK shell and much remaining application orchestration, asynchronous jobs, mutations, playback/export lifecycle. About 2,700 lines; major integration hotspot. |
| [metadata.py](../timelapse_maker/metadata.py), [viewer.py](../timelapse_maker/viewer.py), [preview.py](../timelapse_maker/preview.py) | Shared bounded headers/source regions, transient viewport geometry and native inspection; no schema changes or pixel arrays for whole sequences. |
| [framing.py](../timelapse_maker/framing.py) | Current crop geometry, hit testing and fitted image coordinates; drawing remains in `app.py`. Advanced transform tools do not exist here yet. |
| [timing_ui.py](../timelapse_maker/timing_ui.py), [retime.py](../timelapse_maker/retime.py), [retime_ui.py](../timelapse_maker/retime_ui.py) | Trim editor, shared speed-curve model/integration, Retime graph/editor. |
| [deflicker.py](../timelapse_maker/deflicker.py), [deflicker_ui.py](../timelapse_maker/deflicker_ui.py) | Analysis sessions, source signatures, disk samples/gains, ROI/graph/control UI. |
| [native.py](../timelapse_maker/native.py) | Native binary discovery and command construction for exports, stills and caches. |
| [runner.py](../timelapse_maker/runner.py) | Progress/logs, cancellation/escalation, private job cleanup, memory-scope launch and persistent worker support. |
| [playback.py](../timelapse_maker/playback.py) | Bounded native window cache, prefetch and display-session lifecycle. Do not move whole-sequence pixels into Python. |
| [combined.py](../timelapse_maker/combined.py) | Headless combined operation using ordered immutable project snapshots, common-output preflight, per-clip correction and one output worker. |
| [export_ui.py](../timelapse_maker/export_ui.py), [presets.py](../timelapse_maker/presets.py) | Delivery UI/format mapping and compatible preset persistence. |
| [_storage.py](../timelapse_maker/_storage.py) | Atomic publication primitives; reuse rather than writing ad hoc replacement logic. |
| [proxy.py](../timelapse_maker/proxy.py) | Older FFmpeg executable-based proxy builder; retained legacy/fallback code, not the modern Timing implementation. |
| [native/renderer.cpp](../native/renderer.cpp) | Direct FFmpeg decode/filter/encode/mux, preflight, stills, cache output, analysis, retained worker and combined manifest handling. One writer at a time. |
| [native/color.hpp](../native/color.hpp), [native/exposure.hpp](../native/exposure.hpp) | Source color interpretation and high-precision exposure correction. |
| [native/resample.hpp](../native/resample.hpp), [kernels.cu](../native/kernels.cu), [cuda_backend.cpp](../native/cuda_backend.cpp), [hip_backend.cpp](../native/hip_backend.cpp) | Geometry/reference resampling and optional native GPU backends. HIP source is not AMD qualification. |
| [native/memory.hpp](../native/memory.hpp) | Linux process limits, required cgroup checks and RSS watchdog. |
| [meson.build](../meson.build), [native/meson.build](../native/meson.build), [meson_options.txt](../meson_options.txt) | Build/install rules, optional backend flags and native checks. |

Important contracts to preserve:

- `SequenceRef` currently identifies directory/prefix/suffix/first number/padding, with its durable UUID stored separately in `Project.clips`. Selected references are the canonical combined-export order; active reference is separate. Crops and timings are per reference. Relink updates references in all these places while preserving registry IDs and rejecting merges.
- Projects contain edits and paths, not preview-cache pixels. Versions 1–8 load through the current migration path; unsupported newer versions fail. Invalid data must not silently replace an existing export or project.
- `ProjectHistory` retains at most 100 undo snapshots by default. Catalog paths and the persisted clip registry still grow with discovered clips; this is a count bound on snapshots, not a byte budget or a constant-memory guarantee. The current semantic/session gate is mapped in [M2 acceptance](M2_ACCEPTANCE.md); catalog-scale and long-session qualification remain separate.
- Trim is inclusive and zero-based in the core. Reuse existing UI conversions and `TimingMap`; do not create a second time model in an adapter or framing animation.
- Retime integrates inverse speed through the trimmed domain, maps output ticks consistently and preserves final holds. Node/map caches have explicit caps and reject precision failures rather than silently degrading quality.
- Deflicker analyzes every included source frame and applies the same high-precision correction before geometry. Do not estimate correction only from displayed preview frames.
- Combined output uses one encoder/muxer, releases clip-local resources and requires a common output geometry/aspect/color contract. It deliberately uses two ProRes encoder threads; separate exports use budget-admitted parallelism. Do not increase either simply because a benchmark is slow.
- Separate and combined jobs publish atomically after success. Cancellation, invalid inputs and late worker failure must retain prior outputs and clean private scratch.

## 6. What has been developed and where the evidence lives

The history is extensive; the documents below are the evidence index rather than a suggestion to rerun every experiment.

| Development stage | Outcome | References |
| --- | --- | --- |
| Audit/refactor and 0.5.1 | GTK package separation, rendering/persistence hardening, Flatpak smoke checks; old release bundle preserved | [Release notes](RELEASE_NOTES_0.5.1.md), [historical migration plan](IMPLEMENTATION_PLAN_0_5.md), Git history before checkpoint |
| Approved redesign | Lime identity; reviewed Import, Sequences, Framing, Timing, Export, Preferences, Project and Relink studies | [Design index](design/README.md), [workflow decisions](WORKFLOW_ROADMAP.md) |
| Engine decision | C++ native processing selected after Rust/C++ assessment, retaining Python orchestration/GTK | [Assessment](ENGINE_ASSESSMENT.md), [direct libraries](DIRECT_LIBRARY_ASSESSMENT.md), [native renderer](NATIVE_RENDERER.md) |
| Native foundation | Pinned private FFmpeg libraries, required packaged worker, encoder preflight, managed SDR/precision and enforced process budgets | [Baseline](BASELINE.md), [color/memory](COLOR_AND_MEMORY.md), [packaging](PACKAGING.md) |
| Import responsiveness | Background scanning/metadata, native stills/thumbnails, bounded cache, virtualized cards | [Real-photo GUI benchmark](REAL_PHOTO_GUI_BENCHMARK.md), [preview performance](PREVIEW_PERFORMANCE.md), scan/thumbnail/virtualization records in `benchmarks/engine/` |
| Playback | Decode/resize preparation improvements, bounded windows, sparse Retime preparation, loop prefetch, retained native/CUDA worker | [GPU worker](GPU_PREVIEW_WORKER.md), [Flatpak GPU](FLATPAK_GPU.md), playback/retime validation records |
| Timing | Trim and holds, editable Retime nodes/handles, Deflicker analysis and approved screen | [Architecture](ARCHITECTURE.md), [Deflicker](DEFLICKER.md), trim/retime/deflicker validation JSON |
| Memory investigations | Retention and cold-cache attribution, AC-powered soaks, local soft reclaim, bounded telemetry and post-capacity plateau | [Two-hour AC soak](CUDA_TWO_HOUR_AC_SOAK.md), [cold launch](CUDA_COLD_LAUNCH.md), [soft reclaim](CUDA_SOFT_RECLAIM.md), [telemetry hour](CUDA_TELEMETRY_HOUR.md) |
| Larger workloads and parallelism | Entire supplied catalog; full-resolution exports; ProRes/analysis profiling; bounded encoder and decode parallelism | [Larger workloads](LARGER_WORKLOADS.md), [profile](EXPORT_ANALYSIS_PROFILE.md), [parallelism](BOUNDED_PARALLELISM.md) |
| Export workflow | Playback paused/released during export; presets; approved delivery layout; Sequences-owned combined mode/order | [Workflow](EXPORT_WORKFLOW.md), [presets](EXPORT_PRESETS.md), [layout](EXPORT_LAYOUT.md), [combined](COMBINED_EXPORT.md) |
| Color tagging | Explicit EXIF sRGB recognized without changing pixels, with ICC precedence and sequence validation | [EXIF color](EXIF_COLOR.md), [validation JSON](../benchmarks/engine/exif-color-validation-2026-11-28.json) |
| Latest long qualification | Full CPU/CUDA combined renders with correct tags and exact separate/previous-renderer parity | [Long updated-renderer report](LONG_EXIF_COLOR_EXPORT.md), [validation JSON](../benchmarks/engine/exif-color-long-validation-2026-11-28.json) |

Historical concurrency experiments are superseded by the user's final export workflow. Old CPU-only packaging statements and open Deflicker/Export implementation tasks are also superseded by later slices. Read dated measurements as measurements of that artifact, not timeless current behavior.

### Latest verified facts

The installed EXIF-aware foundation passed **425 distinct Python checks** (20 new + 405 affected existing), plus native color assertions. Twenty focused checks repeated against the installed payload; they are not 20 additional distinct checks. One compiler/loader-dependent fsync fault-injection case skipped and four deliberate memory-failure cases were excluded. Historical suites overlap; do not add their totals together.

The latest long test uses two 999-photo sequences, 1,992 trimmed inputs and 1,911 output frames per backend, at 4K/24 fps/ProRes HQ 10-bit. CPU and CUDA run sequentially for roughly 33 guarded minutes each. All **3,822 frames** match current separate-export encoded payloads and the previous renderer's decoded YUV pixels. Combined outputs and all four references carry BT.709 primaries/matrix, sRGB transfer, limited range and 1:1 sample aspect.

App charged peaks are **1284.316 MiB CPU / 1284.320 MiB CUDA**. No export-campaign swap, hard-limit, OOM or guard-stop event occurs. Soft-reclaim events are expected. Settled second-clip anonymous-memory spans are 0.332/0.348 MiB; explicit completion events return to about 34 MiB. GPU-wide usage returns to 4 MiB. Source inventory, all 35 tracked installed hashes and scratch cleanup pass. Twenty-six guard/diagnostic checks pass; no unnecessary production-suite repeat was performed on the unchanged payload.

These are headless CPU/NVIDIA results. Earlier GUI playback tests include desktop interaction and focus changes; do not turn average near-24-fps throughput into a guarantee of uninterrupted visible presentation. The current soft-reclaim policy's one-hour evidence and the earlier two-hour artifact are distinct qualifications. AMD, multi-hour repeated exports, HDR and other-platform execution remain open.

Report-generation pitfall: the latest export campaigns pass both guards, but a later shared-scope summary wrapper rejects expected `memory.high` events after successful work. Its inner guard passes with no hard-limit/OOM event. Original failure reports are retained; guarded reconciliation passes without changing guards/limits. Preserve separate outer/app scopes and distinguish soft reclaim from genuine containment failures. Details are in the long report and local `finish-verification.json`.

## 7. Color, precision and resource policy

The production worker directly uses FFmpeg libraries; it is not a Python wrapper invoking the FFmpeg app for native exports. Python owns workflow/state and bounded metadata, not whole-sequence image arrays. Test FFmpeg/ffprobe tools independently verify outputs; the older proxy/fallback command paths still exist.

Managed conventional RGB/grayscale ICC sources convert through LittleCMS into **16-bit nonlinear sRGB** before geometry. Explicit decoded EXIF `ColorSpace=1` without ICC supplies BT.709 primaries and sRGB transfer without converting samples or replacing the JPEG matrix/range. ICC takes precedence. Missing, uncalibrated or unsupported EXIF preserves existing decoded color metadata; no default is guessed. Conflicting decoder tags or changing effective unprofiled primaries/transfer fail. This is not full raw-EXIF schema validation, an Adobe RGB EXIF implementation, wide-gamut output or HDR support.

Current delivery choices are H.264 MP4, H.265 MP4, VP9 WebM, ProRes 422 HQ MOV, DNxHR HQ MOV and FFV1 MKV. ProRes is 10-bit and FFV1 preserves 16-bit RGB; several other current presets are 8-bit. CUDA/HIP image processing is not hardware video encoding. Unsupported float/PQ/HLG input and unqualified managed transparency are rejected rather than silently reduced. Calibrated display agreement remains open; display transport is currently 8-bit even where processing/export is higher precision.

| Guard | Current value |
| --- | --- |
| App soft reclaim / hard cap | 1280 / 2048 MiB |
| App swap | 0 |
| Group handling | `OOMPolicy=kill`, verified `memory.oom.group=1` |
| Diagnostic app charged-memory stop | 1536 MiB |
| Aggregate RSS stop | 2048 MiB |
| Available host-memory reserve | 3 GiB |
| GPU free-memory reserve | 512 MiB globally |
| Disk reserve | 5 GiB |
| Telemetry | Bounded rings, normally 2048 samples; retain whole-run scalar extrema |
| Long combined deadline | 40 minutes inner per backend; 180 seconds per frame-hash command |
| Power | Require AC during sustained qualification |

Canonical policy: [packaging/flatpak-memory.conf](../packaging/flatpak-memory.conf). Local installed drop-in:

```text
/home/carlosm/.config/systemd/user/app-flatpak-io.github.reelmesh.PyTimelapseMaker-.scope.d/50-memory.conf
```

Native CPU processing also uses address-space limits; GPU paths require verified cgroup containment and use data-allocation limits plus an RSS watchdog. Memory charged to a scope includes cache and kernel allocations and is not interchangeable with RSS or VRAM. The local drop-in is qualification configuration, not a completed portable distribution policy. Do not weaken these constraints to obtain a passing performance number.

## 8. Build, test and local artifact map

The captured foundation uses GNOME 51, app-private GTK **4.24.2**, libadwaita **1.10.0**, LittleCMS **2.19** and private FFmpeg **8.1.3** shared libraries. These are verified captured versions, not a claim that they remain the latest upstream releases. Pins and provenance are in [runtime-baseline.json](../packaging/runtime-baseline.json), [gtk.json](../packaging/gtk.json) and [native-dependencies.json](../packaging/native-dependencies.json).

The controlled FFmpeg build disables programs and enables the required image decoders, filters, encoders/muxers and external codec libraries. Its build enables GPL components; the app's own MIT license and the dependency package are separate release concerns. Complete the source/license/distribution review in [PACKAGING.md](PACKAGING.md); do not infer distribution readiness merely because the application is open source.

The ordinary Flatpak manifest is CPU-only. [build-flatpak-cuda.sh](../packaging/build-flatpak-cuda.sh) supports the current local optional module/PTX build with machine-specific toolchain inputs. That is not finished portable GPU release packaging. HIP defaults to disabled. Hosted native/portable CI workflows are now committed but their remote execution has not been demonstrated by this handoff.

| Local path | Purpose |
| --- | --- |
| `build-native-foundation/app` | Mutable package staging; verify hashes before using `--app-path` |
| `build-native-foundation/test-env/bin/python` | SDK-compatible test environment |
| `build-native-foundation/cuda-cold-launch/payload/usr` | Local reference test SDK/tools; machine-specific |
| `build-native-foundation/exif-color/installed.json` | Latest installation provenance and 35 payload hashes |
| `build-native-foundation/exif-color/run-regression.py` | Recent guarded affected-suite launcher |
| `build-native-foundation/exif-color/compile.sh` | Renderer compilation and native color assertion reference |
| `build-native-foundation/exif-color-long/run.py` | Known-good sequential installed long-test launcher pattern |
| `build-native-foundation/exif-color-long/scope-guard.py` | Memory-aware app-scope guard |
| `build-native-foundation/exif-color-long/` | Raw latest projects, reports, outputs, references and reconciliation |
| `build-native-foundation/combined-export-long/` | Retained pre-fix long outputs used for exact pixel comparison |
| `benchmarks/engine/*-validation-*.json` | Committed compact evidence/provenance; referenced raw artifacts remain local |

Ignored build directories, raw logs, completed videos, the installed Flatpak and original interactive HTML studies are **not recreated by cloning Git**. The checkpoint includes source, canonical PNGs and committed validation records, not the whole workstation. Rebuild missing artifacts through the documented process; do not represent archived local reports as fresh validation on another machine.

Original media, always read-only during tests:

```text
/home/carlosm/Documents/Dev/Py-Timelapse-Maker/timelapse_test_images
```

Inventory: 11,023 photos / 19 sequences, 43,962,287,616 bytes. Preserved metadata-inventory SHA-256:
`d97614605aba799232fb24f01909c428f4cbc0c74c577fd05af0a1018bbb41a4`.
The primary rendition of these photos is the tested image path; metadata about additional MPO/TIFF/WebP images is not broader format qualification.

### Safe validation workflow

1. Choose a fresh ignored artifact directory and capture source/installed/diagnostic hashes. Freeze the files under qualification.
2. Let the primary own the heavy-work queue. Verify AC, memory/disk/GPU headroom and existing policy before starting.
3. Reuse the established pattern: outer user `systemd-run` scope → [host guard](../benchmarks/engine/gpu_assessment_guard.py) → separately contained Flatpak → app-scope guard → **one** workload. Keep source photos mounted read-only.
4. Use the installed payload for installed claims; use explicit staging only after checking candidate hashes. Revalidate driver-extension/SDK paths if the environment changed.
5. Preserve failures and partial reports. Check exact frame/color/state behavior, cancellation/atomic replacement, resource bounds and cleanup—not just exit status or FPS.
6. Record skips and actual scope. Missing native/GPU/display prerequisites do not count as passed coverage. Stop after adequate checks pass unless a new concern justifies more.

Lightweight diagnostic command:

```sh
python -m pytest -q tests/test_gpu_guard.py tests/test_playback_benchmark.py
```

Fresh syntax check:

```sh
python -m compileall -q timelapse_maker
```

For native/media/GUI checks, adapt the guarded launchers rather than issuing an uncontained broad `pytest` command. Recorded task names/output directories deliberately refuse overwriting; use new ones.

**Do not blindly run `packaging/check-native.sh`.** It force-cleans staging, uses four build jobs and runs broad checks. Meson also contains deliberate memory-failure probes. Existing Flatpak qualification builds use `--disable-tests` where needed to prevent those probes; pytest exclusions alone do not prevent build-time tests. The broad pytest exclusion used when applicable is:

```text
not worker_kernel_limits_and_rss_watchdog
and not memory_watchdog_failure_cleans_partial_output
and not kernel_oom
and not scoped_forced_stop
```

Read the selected suite before scheduling it. Preserve compilation settings such as `-ffp-contract=off`, assertions, 64-bit file offsets and the private library paths. Refer to [NATIVE_RENDERER.md](NATIVE_RENDERER.md), [PORTABILITY.md](PORTABILITY.md), [PACKAGING.md](PACKAGING.md) and the actual recent launcher instead of guessing commands from old notes.

**Documentation screenshots.** `docs/images/*.jpg` (README and user guide) come from `build-native-workspace-redesign/qualification/test_docs_screenshots.py`, run through the guarded harness (about 40 s). It drives the real app on the 115-frame test sequence through symlinks, so the originals are never opened for writing. The output folder is left empty so that no local path or user name is published. Recapture after visible UI changes.

## 9. Remaining development and a useful next sprint

The milestone plan is [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md), M0–M8. Foundation, project semantics, workspace, Timing and delivery have substantial implementations but are not wholly complete. Successful benchmarks do not complete missing product features.

The continuation has implemented shared operations and the CLI/MCP inspection and source-region operations described above. The [M2 source acceptance matrix](M2_ACCEPTANCE.md) now passes. The supplied-catalog browsing and copied-media recovery checks now pass. The available-local format/storage/ten-minute session checks also pass. The user explicitly authorized M4 while retaining those M3 boundaries. Crop locks/presets and Pan & Zoom have passed source acceptance. The [Straighten/perspective/Flip source gate](M4_STRAIGHTEN.md) also passes. The [Warp source acceptance gate](M4_WARP.md) passes. [M4 Lens Correction](M4_LENS.md) passes source acceptance. The [M5 timeline continuation](M5_TIMELINES.md) passes source acceptance; continue M6 delivery/Preferences/full automation while retaining broader M5 artistic/device acceptance. Keep M3 user visual, camera-native format, physical-storage and longer-duration acceptance open. Extend adapters alongside each feature; do not move all M6 automation ahead of the application. The [execution checkpoint](IMPLEMENTATION_PLAN.md#current-execution-checkpoint--28-november-2026) tracks unfinished obligations across M0–M8. This is a prioritization within accepted scope, not permission to redesign the app or remove approved features.

### First integration slice (initial implementation now present)

The shared scan/edit/save/export workflow, initial CLI and local MCP/frame-inspection workflow are implemented; the following describes the wider target, including remaining operation coverage and semantic acceptance. Durable identity is now implemented. See [current scope](SHARED_OPERATIONS.md).

Extract the smallest display-independent application-operation layer needed for an existing vertical workflow: open/create project, scan/select/view clips, set crop/timing, save/reopen, preflight/render/cancel, inspect result. Reuse `Project`, validators, history, `native_command`, `ExposureSession`, `render_combined` and the runner. Do not create a second engine or duplicate GUI business logic in CLI/MCP handlers.

Agree stable clip/session identifiers, revision/conflict behavior and the migration boundary before adding more persisted schema. Existing path-based references, save/relink behavior and old project loading must remain compatible. Establish a bounded history policy rather than allowing unlimited snapshot retention. Keep the initial API small and concrete; do not spend a sprint designing a universal framework.

The acceptance test is the same saved edit state and rendered result through GUI and a headless operation, with stale changes rejected predictably and previous files preserved on failure. Then expose the same operations through an initial CLI and local MCP adapter, with structured errors, progress, cancellation, capabilities and output paths. Add preview/frame inspection for visual verification. Explicit overwrite/file scope and revision behavior must be shared, not independently invented by each adapter.

### Subsequent complete slices

This is a feature backlog, not a new dependency order. Follow M3–M6 in the implementation plan; Preferences may proceed independently only after its shared settings contract is stable.

| Priority | Deliverable | Completion check |
| --- | --- | --- |
| Crop/viewer finish — source slice implemented | Fit/zoom/pan, ratio locking, saved/social crop presets and removal/Undo are implemented; see [crop acceptance](M4_CROP.md) | Preserve source-coordinate/persistence/export parity; user visual acceptance remains open |
| Preferences | Approved layout and real settings for relevant defaults, viewer, cache/resources/backend | Persisted settings reach actual operations and respect established safety ceilings |
| Pan & Zoom — source acceptance passed | Direct/numeric Start/End source boxes, selection/swap/bypass/reset, shared output clock, fixed crop/source canvas and native CPU RGB16 output | Preserve the [passed source gate](M4_PAN_ZOOM.md), End holds, project/automation parity and explicit display approximation |
| Straighten — source acceptance passed | Horizon/manual rotation, opposite-edge/four-corner guides, auto-fill and flips; schema-12 per-clip state and shared operations | Passed [source acceptance](M4_STRAIGHTEN.md); preserve raw guide coordinates, corrected-canvas Crop/Pan & Zoom and native precision |
| Recovery/inspector | Verified manual relink candidates with complete/partial/ambiguous review; richer real metadata | Preserve edits offline and after relocation; no guessed source identity or implied unsupported formats |
| Combined timeline | Fit-all by default, scroll/zoom detail, entire-clip selection and active-clip navigation | Sequences remains owner of mode/order; preview/time mapping agrees with combined export |
| Warp — source acceptance passed | Custom cell grids, retained normalized anchors, independent Influence/Diffusion, pinned smooth field, bounded inverse and shared schema-13 state | Passed [source acceptance](M4_WARP.md); preserve full-canvas editing, saved Crop/Pan & Zoom, no-fold checks and native precision |
| Lens Correction — source acceptance passed | Explicit compatible Lensfun profile, independent manual distortion, transient alignment grid and portable schema-14 snapshots | Passed [guarded calibration/native/GUI/CLI/MCP checks](M4_LENS.md); continue M5 Timing/timelines |
| Release closure | Broader source/device failures, accessibility/visual acceptance, portable GPU packaging, release provenance | Honest supported matrix and reproducible tagged source/artifacts; actual AMD validation when available |
| Later ports | Windows/macOS process/loader/filesystem/UI packaging; platform GPU strategy | Actual target execution and project interchange, not merely cross-compilation |

For geometry, define coordinates and transform order first. The accepted plan places lens correction before perspective/warp/animated framing and prefers composing compatible transformations into one resampling pass. Evaluate suitable maintained calibration/image libraries rather than copying prototype math into production. Qualify CPU/reference behavior before advertising acceleration. Hardware encoding is a separate feature from CUDA/HIP framing/correction.

Do not start another unchanged long soak by default. The latest renderer already has the recorded long qualification. Schedule more when a changed code path, failure, release gate or explicit user request makes it useful.

## 10. Explicit agent operating plan

**This is an instruction from the user: use agents proactively, and give them implementation ownership when useful.** Review-only delegation while the primary implements everything does not meet the intended workflow. Root [AGENTS.md](../AGENTS.md) carries this requirement into future chats automatically.

Use available slots, typically a primary plus three agents. Start with a short source/status check, then assign bounded work with named files and acceptance criteria. Keep dependent interface decisions sequential; implementation behind an agreed interface can proceed concurrently. The primary integrates and has useful work of its own rather than only waiting for agents.

Example first sprint allocation:

| Owner | Concrete assignment | Ownership / dependency |
| --- | --- | --- |
| Primary / integrator | Agree the operation contract, preserve schema compatibility, wire GUI operations, integrate and run final checks | Own `app.py` integration; assign `project.py`/`engine.py` ownership explicitly. Control the single heavy-work queue. |
| Agent A — operations | Implement the small shared operation/session layer and focused state/revision/history tests | New operation module and its tests; any shared-model changes require explicit sole ownership. |
| Agent B — CLI | Implement a thin user-facing adapter and contract tests for the agreed existing workflow | New CLI files/tests; consume Agent A's contract, do not duplicate editing/rendering logic. Can prepare parser/schema tests before A finishes. |
| Agent C — independent UI or MCP slice | Implement a dedicated Preferences module **or**, once the operation contract is stable, the initial local MCP adapter | Assigned new module and tests. Primary wires `app.py`. Choose one coherent package, not both by default. |

For a later Framing slice, split native/reference algorithm work, model/persistence work and UI interaction only after the transform interface is fixed. Assign `renderer.cpp`, `project.py` and `app.py` to one writer each. Independent review can use an agent after its implementation task finishes or when a slot opens.

Every task message should specify: objective, current source baseline, owned files, interface assumptions, forbidden overlaps, required checks, resource restrictions and expected completion report. Agents should return code and evidence, not merely recommendations. Integrate their changes, resolve conflicts, review edge cases and finish the whole slice.

**Heavy work is globally sequential across agents.** No agent independently launches builds, native/media suites, GPU jobs, GUI stress runs or soaks. The primary runs them or explicitly grants the slot. During a long run, agents can review, author tests or implement unrelated assigned work, but must not modify the frozen payload, source inputs or diagnostics being measured. Do not create extra worktrees as a substitute for coordination unless isolation is actually needed.

If a task genuinely cannot be split or tools are unavailable, explain that briefly. Avoid token agent use for trivial edits. Commit coherent reviewed slices rather than accumulating another large uncommitted development state. User authorization for this handoff/checkpoint is not blanket authorization to publish a release or force-push.

## 11. Release and risk register

- Actual AMD/HIP hardware qualification awaits the user's future Linux machine. A compiled HIP module is not a passed device test.
- Windows/macOS application/native execution remains unqualified. Portable CI configuration and local GCC/Clang/sanitizer checks are not hosted Windows/MSVC or macOS evidence.
- Portable GPU toolchain/driver packaging and distribution of resource containment are unfinished. The local policy must not be mistaken for a universal installed default.
- Real-camera/LUT profiles, calibrated display agreement, HDR and broader format/color cases remain open within their documented boundaries.
- Session revision checks, cooperating-writer file conflicts and bounded history are implemented in the continuation. Persisted project-clip identity is implemented, but verified media matching remains unfinished; reuse current project/menu/undo behavior.
- Full Preferences, full CLI/MCP coverage and GUI session attachment remain product gaps. M4 framing has recorded source gates; the M5 combined preview/timeline passes source acceptance, with broader visual/device acceptance still explicit.
- Complete visible acceptance, keyboard/accessibility/HiDPI, cancellation/failure matrix and source/license/release packaging remain release gates.
- Historical reports are scoped to their source/artifact/hardware. Read dates/hashes and limitations; do not advertise all past results as measurements of a new build.
- Original photos, existing exports, project edits and atomic replacement behavior are protected throughout development. Never normalize destructive actions as a testing convenience.

## 12. Historical kickoff · Superseded by the approved plan above

```text
Continue Timelapse Maker development from this project.

Read AGENTS.md and docs/DEVELOPMENT_HANDOFF.md first. Verify the current
branch/status and that the complete development checkpoint 100bdb1 and
the subsequent handoff commit are present. The current continuation workspace is:
/home/carlosm/.codex/worktrees/6638/Py-Timelapse-Maker
Branch: codex/shared-operations. Preserve and inspect its uncommitted work.

Use agents proactively for substantive implementation, not only reviews.
Assign independent workstreams and explicit file ownership early; keep
the primary responsible for integration and a concrete workstream.
Agree shared interfaces first. Only one heavy build/render/media/GPU/GUI
qualification may run at a time across the team, with all existing guards.

Start with a short current-state check and read docs/AUDIT_MUST_FIXES.md, then docs/CODE_AUDIT_2026-11-29.md. Findings 1–3 are fixed with 42 targeted passing checks; findings 4–20 remain open. Preserve atomic publication and stale-save protection. The installed branches do not yet include these fixes.
Use narrow agent briefs, targeted checks and concise handoffs. The user will
commission broad review from another model; do not repeat a broad audit here.
The preceding M4 source slices, including Lens Correction, passed their recorded
gates. M5 adds the shared output timeline and combined preview transitions;
378 focused and 33 additional distinct guarded checks pass. M6 Preferences now
passes 71 targeted checks; delivery-preset automation passes 53 targeted checks.
Software profiles/storage admission now pass 88 distinct targeted checks; The subsequent x265 multilib runtime now qualifies Main/Main 10.
The running-GUI bridge now passes 27 distinct targeted checks. GUI file/playback/export actions now pass 104 distinct targeted checks. Final local CPU semantic acceptance now passes three targeted checks, including exact GUI/CLI/MCP RGB16 output parity. M6 runtime/installed-bridge qualification now passes 31 distinct targeted checks on the separate m6-qualification branch. Local NVIDIA hardware encoding now passes 48 distinct guarded checks on the updated qualification branch. Continue broader device/platform, combined GPU-processing/encoding and human acceptance work while retaining broader M5 artistic/device acceptance. Preserve the fixed full-source coordinate extent,
Lens-corrected Straighten guides, corrected-canvas Crop/Pan & Zoom,
output-clock End holds, native precision and the display/native distinction.
Keep M3 user visual, camera-native format, physical-storage and longer-session
limits documented in docs/M3_FORMAT_STORAGE_SESSION.md. M4 was explicitly
authorized without claiming that those gates are closed. Do not repeat unchanged
soaks; preserve safeguards and finish the remaining tools in planned order.
Read docs/VERIFIED_RELINK.md before modifying recovery; verified review/apply is
implemented, with explicit legacy-baseline and sampled-identity limits. Read docs/M2_ACCEPTANCE.md for the passed Linux/CPU
source gate and retained release/visual/platform boundaries. Stored-raster
orientation parity is checked on synthetic JPEG/TIFF/PNG/still WebP; preserve it. Standalone validation now exists. Schema-9 source identity and offline registry
retention are implemented; read docs/SHARED_OPERATIONS.md. The shared operations
and initial CLI/MCP already exist; extend them rather than recreate them.
Delegate independent implementation packages after agreeing the contract. Reuse the existing immutable models, history, validators,
native worker and runners. Develop CLI/MCP adapters against the same
operations. Do not repeat unchanged long soaks instead of implementing
missing approved functionality.

Keep the approved UI designs and user workflow decisions. For visible
changes, compare actual screens with the designs as the work proceeds.
Preserve source photos, image precision, project compatibility, atomic
output behavior and bounded memory. Commit coherent reviewed slices and
report actual checks, skips and remaining qualification limits honestly.
```

This handoff was assembled using three agents for independent source/architecture, roadmap/design and validation/commit-inventory review. Its creation does not claim a fresh GUI walkthrough, rebuilt package or new media qualification. Current validation is cited above; fresh syntax, link/inventory and commit checks accompany the handoff.
