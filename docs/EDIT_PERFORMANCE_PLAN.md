# Edit performance, effect stack and Stabilize v2 — plan (16 December 2026)

Status: **in implementation.** Phase 0 baseline, phase 1, the first phase 2 slice, phase 3 and phase 4 done (§8); decisions in §7. It answers the user's 16 December request: scrub at all times,
an interchangeable tool stack, smooth scrubbing with effects on, use of every processor in the machine, visual
cues for background work, and six smaller changes (Inspector order, click-to-enable, middle-drag numbers, richer
import cards, Stabilize zoom/jumps, a tracking sub-timeline).

## 1. Why scrubbing is slow today (measured, not assumed)

| Path | What happens now | Cost |
| --- | --- | --- |
| Proxies (`scrub_cache.py`) | Viewer-sized JPEG windows of the **unedited** photos, built in the background | Fast to read |
| Playback cache (`playback.py`) | Native worker renders exposure curves only (Deflicker, ramp, colour drift) | 24 fps on CUDA |
| Geometry in the viewer | Lens, Level, Transform, Crop, Warp, Pan/Zoom, Stabilize are drawn **by GTK** as a 3,200-triangle mesh over the proxy | Fine on NVIDIA; on the Intel iGPU the Vulkan renderer stalls when the mesh changes (the 16 December freeze) |
| Spots, Denoise | Applied only in the full-resolution still preview; scrubbing bypasses the proxies while Spots is on | One full decode per scrub step |
| GTK presentation | Runs on the **Intel** iGPU (default Vulkan device for the display) | The NVIDIA card is used only by the native worker |

So the stack is applied in three different places (native exposure, GTK geometry, full-resolution stills), which
is why adding a tool changes how fast scrubbing is, and why some tools disappear during scrubbing.

## 2. How the professional editors do it

- **Proxy / optimized media.** Every NLE decodes small intermediate media for editing and keeps the originals for
  delivery. We already have this (`scrub_cache.py`); it must become complete and always-used.
- **A real-time GPU pipeline.** Resolve and Premiere's Mercury engine apply the whole effect stack per frame on the
  GPU; most effects never need pre-rendering. Premiere's own note: many effects that are red (needs render) in
  software mode are only yellow with GPU acceleration.
- **A render cache for what is not real-time.** Resolve's *Smart* cache automatically caches nodes that use
  noise reduction, motion blur and plug-in effects; a red line above the timeline means "to be cached", blue means
  "cached and will play in real time". Final Cut starts background rendering 0.3 s after you stop working.
  Premiere renders preview files for red segments on demand.
- **Invalidation by upstream change.** A cache entry is valid for the exact settings of its stage and everything
  before it; changing a later stage does not throw it away.
- **Visible state.** Every one of them draws the cache state over the timeline and shows progress.

We adopt the same structure, sized for timelapse (stills, not video; up to thousands of frames per clip).

## 3. Decisions proposed

### 3.1 One pipeline, finished frames

The viewer always shows **finished pixels produced by one native pipeline**, never a GTK mesh. The same
`RenderSettings` drive export and preview; the preview only differs in source (proxy) and size.

```
original photo ─► proxy (viewer size, cached)                                    [decode]
proxy ─► exposure (Deflicker, ramp, colour drift) ─► Spots ─► Denoise ─► CACHE A  [heavy, temporal]
CACHE A ─► Stabilize ─► Lens ─► Level/Transform ─► Crop ─► Warp ─► Pan/Zoom ─► viewer  [real-time]
```

- **Real-time stages** (every geometry stage, Stabilize as a per-frame matrix, exposure curves) run per frame on
  the GPU from cached inputs. They never need pre-rendering, so toggling or editing them keeps scrubbing smooth.
- **Heavy stages** (temporal Denoise; Spots when many) render into **Cache A** in the background. Cache A is keyed
  by the proxy fingerprint plus the settings of every stage up to Denoise, so geometry edits never invalidate it.
- **The GTK mesh stays only as a drag aid**: while a handle is being dragged, the viewer may show the mesh for
  immediacy, and the finished frame replaces it on release. No mesh during scrubbing.
- **Interchangeable stack**: every tool can be turned on or off in any combination; the pipeline order is fixed
  internally (as in Resolve's Edit inspector) so results are deterministic and identical to export. Removing a tool
  removes exactly its effect; the next frame drawn already reflects it.
- **Resting refinement**: when the playhead rests for ~0.3 s, the existing full-resolution still preview replaces
  the proxy frame, as today. Export stays full precision from originals; proxies and caches are display-only.

### 3.2 Hardware policy: CPU → +iGPU → +dGPU

Detected at startup and shown in Preferences → Performance, with the role each device is given:

| Available | Decode originals | Build proxies | Real-time stack | Heavy stages / export | Presentation |
| --- | --- | --- | --- | --- | --- |
| CPU only | CPU threads | CPU | CPU (reduced size while scrubbing) | CPU | software |
| CPU + iGPU | CPU (+ VA-API JPEG trial) | CPU | iGPU (Vulkan compute) — **later**, CPU first | CPU | iGPU |
| CPU + iGPU + NVIDIA | CPU + nvJPEG trial | CPU/NVIDIA | **NVIDIA (CUDA, existing worker)** | NVIDIA | iGPU (display is attached there; a finished texture costs it nothing) |

- On this PC: Intel UHD (CML GT2) presents, the Quadro RTX 3000 computes, the 12 CPU threads decode.
- With finished frames, presentation is a texture upload, which the iGPU handles easily; the 16 December freeze
  was the mesh, not the iGPU. Decided: no option to present on NVIDIA (see §7).
- AMD/HIP and Vulkan-compute paths are **not qualified** and are not advertised until tested.
- Existing safeguards stay in kind (a kernel-enforced memory ceiling, zero swap, group OOM kill, a VRAM reserve,
  one heavy workload at a time); their **sizes** are computed per machine as described in §3.4.

### 3.4 Resource budgets computed from the machine, not fixed

Today every limit is a constant: a 2 GiB app-scope cap (`packaging/flatpak-memory.conf`), a 4 GiB renderer working
budget (`TIMELAPSE_MEMORY_MIB`), a 3 GiB host reserve, a 5 GiB proxy disk ceiling. These were sized to qualify an
older build safely; they leave a 32 GB or 64 GB workstation mostly idle. Replace them with one function,
`resources.budgets()`, computed at startup and refreshed before each job, whose inputs are:

- installed RAM (`MemTotal`), live `MemAvailable`, memory pressure (`/proc/pressure/memory`);
- the kernel ceiling actually in force on the app's own cgroup (`memory.max`, `memory.high`);
- VRAM total and free per GPU (NVML, already used by the hardware meters);
- free space on the cache volume (`statvfs`), and CPU threads.

**RAM.** The kernel ceiling becomes proportional: the scope drop-in changes to `MemoryHigh=45%`, `MemoryMax=50%`
(systemd accepts a percentage of physical memory), keeping `MemorySwapMax=0` and `OOMPolicy=kill`. Inside it the app
plans with

```
ceiling   = min(cgroup memory.max, 50% of RAM, RAM − 6 GiB), never below 2 GiB (today's qualified minimum)
reserve   = max(3 GiB, 10% of RAM)          # always left to the rest of the system (today's 3 GiB is the floor)
admit job only if  MemAvailable − estimate ≥ reserve
```

| Installed RAM | Ceiling (at most) | Host reserve | In-RAM frame cache, at most |
| --- | ---: | ---: | --- |
| 8 GB | 2 GiB | 3 GiB | 1 GiB ≈ 280 viewer frames |
| 16 GB | 8 GiB | 3 GiB | 4 GiB ≈ 1,100 frames |
| 32 GB (this laptop) | 15 GiB | 3.2 GiB | 7.5 GiB ≈ 2,000 frames |
| 64 GB (studio) | 32 GiB | 6.4 GiB | 16 GiB ≈ 4,400 frames |

(Frames at 1280 × 720 RGBA, 3.7 MB each.) The new **in-RAM frame cache** holds decoded, finished viewer frames so
scrubbing a recently visited range costs no decode at all; it sits in front of the disk proxies and Cache A. Under
memory pressure (PSI `some avg10` above 10%) it shrinks first and background rendering pauses, before any
kernel limit is approached. Native workers receive their `--memory-mib` from the same calculation instead of the
environment constant.

**VRAM.** Usable = free VRAM at job start − max(512 MiB, 10% of total), recomputed per job, because other
applications share the card.

**Disk.** Proxies and Cache A keep separate budgets (decision §7.1), each "Automatic" by default:

```
keep_free = max(20 GiB, 10% of the volume) + the existing 5 GiB export reserve
proxies   = min(25% of (free − keep_free), what all open clips need)
cache A   = min(50% of (free − keep_free), what the current edits need)
```

Preferences → Performance shows the detected hardware, each computed budget with "Automatic (currently 14.2 GB)",
and an optional manual cap per budget. Nothing is ever raised above what the kernel limit or free space allows.

**Ceilings, not targets: spend only what earns its keep.** The computed budgets are the most the app may use,
never an amount it claims up front. Every allocation must answer to a visible benefit:

- **Allocate on demand, release when idle.** The in-RAM frame cache fills only with frames the user actually
  visits (plus a short look-ahead around the playhead) and drops to a small floor after a few minutes without
  editing, when the window is minimised, or when the project closes. GPU workers release VRAM and exit when idle,
  as the existing worker already does between jobs.
- **Cache only what is expensive.** Real-time stages are recomputed, never stored. Cache A holds only heavy stages,
  only for clips with those stages on, and only at viewer size. Each piece of data is kept once: a frame in the RAM
  cache is not also kept decoded elsewhere.
- **Render near the playhead first, and not everything.** Background work proceeds outward from the playhead and
  over the clips open in the timeline; it does not render a whole project speculatively.
- **Right-size the work.** Decode with JPEG reduced-scale decoding to the viewer size (as proxies do), use the
  smallest pixel format that keeps display quality, and use as many threads and as much GPU as the current job
  can actually keep busy, not the maximum allowed.
- **Back off for the rest of the machine.** Background rendering runs at low CPU and I/O priority, pauses under
  memory pressure, on battery (unless the user allows it) and while another heavy application is using the GPU.
- **Measure the cost.** Phase 0 and every later phase record RAM, VRAM, disk, CPU and power per scrub, playback and
  background job next to the speed figures; a speed-up that costs a disproportionate amount of resources is
  rejected or justified in the record.

**Safety and tests.** The guards remain; only their sizes change. Unit tests feed synthetic `/proc/meminfo`,
cgroup files and `statvfs` results for 8, 16, 32 and 64 GB machines (and a 2 GiB container) and check every budget
and the admission rule; the deliberately memory-exhausting tests stay excluded as today. Changing the installed
scope drop-in is a host change the user applies (as with today's file); until then the app plans within the 2 GiB
limit it reads from the cgroup, so it is safe either way.

### 3.5 A public release: many machines, no manual setup

The application will be published on GitHub, so everything above must hold on machines nobody here has tested,
installed by people who will not edit system files. The target stays Linux/Wayland (Flatpak first); Windows/macOS
remain the future work listed in [PORTABILITY.md](PORTABILITY.md).

- **Works out of the box, at every tier.** CPU only (including older CPUs: SIMD chosen at run time, no AVX2
  assumption), Intel or AMD integrated graphics, hybrid laptops and desktops whose discrete card drives the display.
- **NVIDIA is the primary acceleration target**, as the most common card for this work. Today the CUDA module is
  built for `compute_75` only, which excludes GTX 10-series (Pascal) and GTX 900-series (Maxwell) cards that are
  still widely used. Phase 4 builds a multi-architecture module with the CUDA 12 toolkit: native code for Maxwell
  (`sm_52`) through current cards plus PTX for newer ones, and a startup check of driver and compute capability.
  CUDA 13 dropped Maxwell/Pascal/Volta, so the toolkit version is pinned for that reason. Budgets per §3.4 adapt to
  the smaller VRAM of older and laptop cards (2–4 GB). The general rule: **compute on the strongest
  qualified compute device; present on the GPU that drives the display** (on this laptop: NVIDIA and Intel).
- **Every accelerated path is optional and probed safely.** Each GPU or hardware-decode path is checked at startup in
  a short-lived subprocess with a timeout, so a broken driver cannot crash or hang the app. Any failure falls back
  to the next tier automatically, and Preferences → Performance says which device does what and why something is
  off ("NVIDIA driver 535 found; CUDA module needs 550 or newer → using CPU").
- **No manual memory configuration.** Today GPU processing refuses to start unless the kernel enforces a memory
  limit on the app with swap off and group OOM (`native/memory.hpp`, `require_gpu_memory_cgroup`). On this machine
  that comes from a hand-installed systemd drop-in. A user installing from GitHub has none, so this safety check
  would switch off their NVIDIA card; that must not happen. Phase 4 must make containment automatic (the runner creating its own limited systemd scope where the
  session allows it, sized by §3.4) and, where no kernel containment is possible, choose between in-process RSS and
  VRAM watchdogs with conservative budgets or CPU with an explanation. That choice is a safety decision the user
  makes when phase 4 starts; the guard is not weakened silently.
- **Storage and screens vary.** Cache placement and prefetch depth adapt to measured disk throughput (SSD, HDD,
  network drive) and to free space; low disk is reported before work fails. The layout keeps working from
  1366 × 768 to HiDPI 4K.
- **Honest support labels.** Configurations are listed as *Tested* (this laptop: Intel UHD + Quadro RTX 3000),
  *Expected to work* (other NVIDIA cards from Maxwell on, Intel graphics) and *Untested* (AMD GPUs/HIP) until each
  is run on real hardware. Nothing untested is
  advertised as tested.
- **Diagnosable from a distance.** A `timelapse-maker --diagnose` command and a Preferences button produce a report
  of detected hardware, drivers, budgets and the last stall dumps, with user names and paths removed, for people to
  attach to GitHub issues. The stall watchdog added on 16 December stays as part of this.
- **Tested without the hardware.** Budget and device-selection logic is tested in CI against simulated machines
  (synthetic `/proc/meminfo`, cgroup files, NVML/Vulkan device lists, `statvfs`), from a 4 GB container to a 128 GB
  workstation with two GPUs. Real GPU paths are qualified on the machines actually available, and recorded as such.

### 3.3 Visual cues at all times

- **Cache bar** over the timeline ruler, per frame: grey = no proxy yet (scrubbing decodes originals, slower);
  amber = heavy stage not rendered (frame shown without it); blue = ready at full stack. Same colours on the clip
  strip and in the Media cards' proxy badge.
- **Viewer badge** when the frame shown is missing a stage: "Denoise not rendered yet · rendering 120/600".
- **Footer activity line** listing the current background job, its progress, and the disk used; click opens a
  small popover with every queued job and a Pause button.
- Background rendering starts after 0.5 s of inactivity, pauses for playback, stills and export (the existing
  admission rules), and resumes by itself.
- Caches are kept until the edit that produced them changes or the project is finalized (export done and the
  user chooses "Free caches", or Preferences → Clear). Least-recently-used eviction inside the disk budget.

## 4. Stabilize v2

Problems reported: the fill zoom is still too large, and the result jumps when the tracked area is partly or
fully covered.

1. **Tracker**: split the analysis area into a grid of tiles (4×4 by default) and phase-correlate each tile (robust
   to the exposure changes of a timelapse, which break feature trackers). Fit **translation, similarity (adds
   zoom and rotation) or perspective** with RANSAC, as Resolve offers. Tiles on moving clouds, water or a passing
   person are rejected as outliers; when too few tiles agree the frame is marked unsure and its motion is
   interpolated instead of integrated, so an occlusion cannot create a permanent jump.
2. **Drift**: match each frame against a rolling key frame as well as the previous frame, so small errors do not
   accumulate into the large offsets that forced the big zoom.
3. **Zoom budget instead of worst case**: the user sets a maximum zoom (default ×1.05, decided). The smoothed path is solved
   so the correction always stays inside that crop (the constrained-path method used by YouTube's stabilizer);
   Lock becomes "as locked as the budget allows". The status reports when the budget limits the result.
4. **Per-axis analysis** checkboxes: Pan, Tilt, Zoom, Rotate (Perspective later), each with its own smoothing.
5. **Tracking sub-timeline** under the viewer, like Resolve's tracker graph: X, Y, Zoom and Rotation curves (raw
   and smoothed), unsure frames shaded, the playhead linked to the main timeline, click to jump, and per-curve
   show/hide. Later: hand-mark frames to exclude.
   *First slice done (18 December):* X and Y (the translation tracker has no zoom or rotation yet), raw and kept
   paths, unsure frames, the needed fill zoom, playhead, click/drag to seek, X/Y isolation, and motion nodes that
   reshape the kept path per axis (`stabilize_nodes`, format 22); see CLEANUP_TOOLS.md. Still open: Zoom and
   Rotation curves (need the v2 tracker), hand-marked exclusions.
6. **Renderer**: the per-frame correction becomes a similarity/perspective matrix composed with the existing
   geometry, so it runs on CUDA with Lens, Level and Warp (today Stabilize forces CPU) and is real-time in §3.1.

## 5. Smaller changes

- **Inspector and rail order** follow the workflow instead of the processing order:
  Trim, Retime → Deflicker, Exposure ramp, Colour drift → Stabilize → Lens, Level, Transform, Crop, Warp →
  Pan/Zoom → Denoise, Spots (last; least used). Shortcuts are unchanged. The processing order (§3.1) is internal.
- **Click to enable**: clicking a tool's Inspector header or its rail icon turns the tool on (neutral defaults, so
  nothing visibly jumps; one undo step) and expands its row. The switch still turns it off. Trim and Retime, which
  have no on/off, just open.
- **Middle-drag on every number field**: one shared controller attached to all `Gtk.SpinButton`s. Horizontal drag
  changes the value by its step per few pixels; Shift ×0.1, Ctrl ×10; the whole drag is one undo step (live
  preview during the drag, commit on release, the pattern Transform already uses); the middle-click paste is
  suppressed on these fields; ↔ cursor while dragging.
- **Import cards** show frame count, format (JPEG/MPO/RAW type), resolution, duration at the project frame rate,
  capture span and interval (from EXIF), size on disk and camera, from the existing header-only facts
  (`sequence_facts.py`, `metadata.py`), loaded off the GTK thread.

## 6. Phases and owners

| Phase | Content | Depends on | Workstream owner |
| --- | --- | --- | --- |
| 0 | Scrub benchmark: per-step latency with each tool combination on real photos; acceptance targets | — | primary |
| 1 | §5 smaller changes (order, click-to-enable, middle-drag, cards) | — | agent A (`inspector_ui.py`, a new `spin_drag.py`, cards in `app.py` by handoff) |
| 2 | Unified native preview pipeline from proxies on CUDA/CPU; viewer shows finished frames; mesh only while dragging | 0 | primary (`app.py`, `playback.py`, `native/renderer.cpp`) |
| 3 | Cache A, keyed invalidation, background rendering, cache bar, badges, activity line, Preferences | 2 | primary + agent B (timeline bar UI) |
| 4 | Device detection and policy with safe probing and fallback (§3.5), automatic memory containment for GPU work, `--diagnose`, `resources.budgets()` (§3.4) replacing every fixed budget, proportional scope drop-in, in-RAM frame cache, Preferences → Performance, nvJPEG / VA-API decode trials | 0 | agent C (`hardware.py`, native decode experiment) |
| 5 | Stabilize v2 tracker, zoom budget, per-axis, sub-timeline, CUDA matrix | tracker independent; renderer step after 2 | agent D (`native/motion.hpp`, `stabilize.py`), sub-timeline UI after 3 |

Acceptance targets (measured in phase 0 and rechecked at each phase): scrubbing a cached clip at viewer size stays
under one frame interval per step (≤ 42 ms at 24 fps) with every real-time tool on; an uncached frame appears in
under 300 ms; no main-loop stall over 100 ms; the stall watchdog stays silent; RSS within the existing caps.

## 7. Decisions (user, 16 December 2026)

1. **Render cache disk budget is separate from proxies**: Cache A and proxies each get their own limit, so rendered
   effects never evict proxies. Both are computed from free disk space (§3.4), not fixed sizes; Preferences can cap them.
2. **Stabilize zoom budget default ×1.05** (up to 5% per edge). When the budget limits smoothing, the status says so.
3. **The NVIDIA card computes, the Intel chip presents.** On this laptop the NVIDIA GPU is a compute accelerator
   and the display hangs off the Intel chip; showing finished frames there is fast. No "present on NVIDIA" option.
4. **No fixed resource budgets** (user, 16 December): RAM, VRAM and disk budgets are computed from each machine (§3.4);
   16 GB is the expected minimum, 32 GB typical, 64 GB in the studio.
5. **No waste** (user, 16 December): the computed budgets are ceilings; the app uses only what a visible benefit
   needs, releases it when idle and backs off for other applications (§3.4, "Ceilings, not targets").
6. **Public GitHub release** (user, 16 December): the app must run well on a large number of configurations with
   no manual setup, degrading tier by tier and explaining why (§3.5).

## 8. Progress

### Phase 0 — scrub baseline (16 December 2026)

`build-native-workspace-redesign/qualification/test_bench_scrub.py`, 60 read-only real photos (4592 × 2584), 1920 × 1000
window, side-by-side viewers, CPU preview backend, proxies built. "Step" is from the step to the new frame being the
viewer texture plus building both viewers' render nodes (the compositor throttles painting of a background test
window, so paint time is not measurable there; GPU rasterisation shows up in the stall column instead). Tools are
cumulative down the table; the Lens profile (vignetting, TCA) is on throughout.

| Tools on | Served from | Step median | Draw median | Longest main-loop stall | CPU (one core = 100 %) |
| --- | --- | ---: | ---: | ---: | ---: |
| none (proxies still building) | proxies | 43 ms | 28 ms | 71 ms | 66 % |
| none | proxies | 30 ms | 15 ms | 52 ms | 61 % |
| + Level, Transform | proxies | 29 ms | 15 ms | 49 ms | 61 % |
| + Stabilize | proxies + GTK mesh | 59 ms | 44 ms | 76 ms | 72 % |
| + Deflicker | proxies + GTK mesh | 58 ms | 42 ms | 79 ms | 71 % |
| + Spots | **full-resolution still** | 217 ms | 5 ms | 77 ms | 104 % |
| + Denoise | **full-resolution still** | 216 ms | 5 ms | 86 ms | 104 % |

Findings that phase 2 acts on: the GTK mesh costs ~30 ms of main-thread work per frame; Spots and Denoise bypass
proxies and decode a full photo per step; `RenderSettings` is rebuilt and validated ~34 times per step (its lens
stability check is now memoised, a small fix made here).

### Phase 1 — smaller changes (16 December 2026)

- Inspector rows and the rail follow the workflow order of §5; the rail groups are separators (text labels made
  the rail taller than a 768 px screen allows). The footer now says corrections combine in a fixed order.
- Choosing a tool (rail icon, Inspector header, or its shortcut) turns it on and opens its row; a tool switched on
  at its neutral setting reads "On · no change".
- Middle-drag on every number field (`timelapse_maker/spin_drag.py`, one window-level controller): 4 px per step,
  Shift ×0.1, Ctrl ×10; the whole drag is one undo step (`ProjectHistory.begin_group/end_group`).
- Import and review cards show frame count, format, resolution, duration at the output frame rate, capture interval
  and span, size on disk and camera (`sequence_facts.card_details`, header reads only, warmed on the scan worker).
  MPO files from cameras are shown as JPEG.
- Verified: 192 guarded tests across the touched suites pass; screenshots
  `qualification/phase1-import-cards.png` and `phase1-edit-page.png`.

### Phase 2, first slice — finished-frame render cache (16 December 2026)

The Edit page's Output viewer now shows **finished pixels from the native renderer** instead of the GTK mesh:

- **Renderer.** Playback cache windows (`--preview-cache`, 24 source frames per worker) accept the per-frame stack:
  exposure curves, Spots, Stabilize (offsets file, now mapped through `--preview-indices`), Lens with vignetting and
  colour fringing, Level/Transform (uniform), Crop and Warp. `--decode-scale` now combines with geometry and crops:
  geometry plans in full-source pixels and only the final tap lookup maps onto the reduced JPEG decode (CPU
  `SpatialMap::sample`, `LensVignetting::apply`; CUDA mirror in `spatial.cu` / `ptm_gpu_spatial_shift`). Full-size
  input is bit-identical to before. Explicit CUDA now runs Stabilize; HIP still rejects it.
- **Recipe.** `native.finished_window_recipe` turns a window command into a finished one and keys it by everything
  that changes pixels (geometry, crop, spots, delivery scale, plan, analysis keys). Analysis files are copied per
  key so a re-analysis cannot change a window mid-build. The scrub proxy builder (`ScrubManager`) gained per-clip
  `Recipe`s, so a second instance (`<cache>/finished`) builds, stores and evicts finished windows with the same
  locking, LRU and pausing. The key is computed off the GTK thread.
- **Viewer.** The Output viewer shows the stack up to the selected tool (as before), so each tool stage has its own
  key; returning to a stage reuses its windows. A miss asks for that window next and draws the mesh meanwhile.
  With Spots on, the Source viewer scrubs on proxies and the healed still follows after 0.3 s at rest.
- **Not yet:** animated Pan & Zoom and per-piece Transform (their geometry depends on the output tick) and Denoise
  (temporal) keep the mesh / still path. Denoise was never shown in the Edit viewer and still is not. The Source
  viewer still draws the mesh for its stage. Finished windows use the CPU unless previews may use CUDA
  (`TIMELAPSE_PREVIEW_BACKEND=cuda`; automatic selection and GPU memory containment are phase 4). Their disk
  allowance currently equals the proxy allowance, as a separate budget. No cache bar or badge yet (phase 3).

Benchmark (`test_bench_scrub.py`, same 60 photos and window as phase 0, Warp selected so Output shows the whole
stack, measured after the windows are built):

| Tools on (cumulative) | Phase 0 step | Phase 2 step (median / p95) | Draw | Longest stall | Output frames finished |
| --- | ---: | ---: | ---: | ---: | ---: |
| none (Lens profile on) | 30 ms | 28 / 31 ms | 22 ms | 39 ms | 90 / 90 |
| + Level, Transform | 29 ms | 30 / 31 ms | 23 ms | 43 ms | 90 / 90 |
| + Stabilize | 59 ms | 37 / 43 ms | 31 ms | 56 ms | 90 / 90 |
| + Deflicker | 58 ms | 37 / 39 ms | 30 ms | 50 ms | 90 / 90 |
| + Spots | 217 ms | 38 / 43 ms | 32 ms | 52 ms | 90 / 90 |
| + Denoise | 216 ms | 48 / 53 ms | 42 ms | 62 ms | 0 (no recipe) |

Building finished windows: about 208 ms per frame on the CPU (Lens profile dominates) and 51–55 ms on the Quadro
RTX 3000; re-rendering 60 frames after a Stabilize change takes 16.5 s on the CPU and 3.6 s with CUDA. The draw
time now includes decoding the finished JPEG on the GTK thread (about 7 ms); prefetching it like proxies is next.
Checks: `tests/test_finished_frames.py` (window vs full-decode still within 3 codes mean, keys, no-recipe cases,
GUI), `tests/test_spatial_cuda_native.py` (19, including reduced decode and Stabilize parity), native geometry,
cleanup, playback and scrub-cache suites, and the viewer/tool GUI suites.

### Phase 3 — render cues and the render cache budget (16 December 2026)

- **Timeline bar** (`timeline_ui._cached_bar`, owner `MainWindow._render_states`): grey = no proxy, amber = proxy
  without the clip's effects (they are rendering, or the recipe is being prepared), green = ready to scrub with the
  finished look. Effects are rendered for the shown clip at the stage on screen; other clips show proxy readiness.
  Hovering the bar explains the colours.
- **Output header note** (amber): "Preparing effects…", "Rendering effects…" while Output shows the mesh
  approximation, "Denoise shows on export only" when Denoise is on. Hidden once the finished frame is shown.
- **Status line**: "Rendering effects · 12 of 48 frames · 0.4 GB" with a progress bar, after proxy building (which
  keeps priority) and never during export.
- **Budget**: `scrub_cache.render_budget` — half the free space above max(20 GiB, 10 % of the volume) plus the 5 GiB
  export reserve, counting the cache's own bytes as available; `render-cache-gib` (0 = Automatic) caps it. The
  render cache now lives beside the preview cache (`~/.cache/timelapse-maker/renders`, analysis copies in
  `renders/recipes`), so Preferences' "Clear cache" no longer removes it.
- **Preferences → Storage → Rendered effects**: usage against the effective budget, Open folder, Clear… (confirmed;
  closes the manager and deletes off the GTK thread), and the Automatic switch or a manual cap.
- **Not done from §3.3**: the activity popover listing every queued job with Pause; Media-card render badges;
  rendering clips other than the shown one; "Free caches" after export. The proxy budget is still the fixed
  `proxy-disk-gib` preference (phase 4 computes it).
- Checks: `tests/test_render_bar.py`, render-budget and Preferences cases, the finished-frame GUI test (bar states,
  note), and the edit/timeline/workspace/warp/app GUI suites (238 guarded tests over two runs). Screenshots
  `qualification/phase3-rendering.png`, `phase3-ready.png`, `phase3-preferences.png`.

### Phase 4, first slice — hardware policy, computed budgets, GPU safety limit (16 December 2026)

- **Decision (user, 16 December):** on a machine without a kernel memory limit the app stays on the CPU and says
  why; Preferences → Performance → GPU safety limit offers **Enable…**, which (after confirmation) writes Flatpak's
  per-app scope drop-in `~/.config/systemd/user/app-flatpak-io.github.reelmesh.PyTimelapseMaker-.scope.d/50-memory.conf`
  with `MemoryHigh=45%`, `MemoryMax=50%`, `MemorySwapMax=0`, `OOMPolicy=kill` (`resources.install_scope_limit`; never
  overwrites a different file). It applies from the next login. The native guard is unchanged; no new sandbox permission.
- **`timelapse_maker/resources.py`:** `read_memory` (meminfo, PSI, own cgroup), `budgets` (§3.4 formulas; the frame
  cache is also at most a quarter of a kernel limit, since the GUI shares it with its workers — 512 MiB under this
  laptop's 2 GiB scope), `admit`, `vram_usable`, `disk_budgets`. Workers get `--memory-mib` from `budgets` (never
  below a kernel limit, as the guard requires) and `--vram-mib` from free VRAM less max(512 MiB, 10 %);
  `TIMELAPSE_MEMORY_MIB`/`TIMELAPSE_VRAM_MIB` still override (qualification uses them).
- **`timelapse_maker/hardware.py`:** DRM + NVML detection, which GPU drives the display, a CUDA probe in a short
  subprocess with a timeout (driver/PTX version and compute capability; no context, no allocation), the tier policy
  `choose`, support labels, and a sanitized `diagnose_report` (`timelapse-maker --diagnose`, or Preferences → Copy
  diagnostic report). The probe runs once per process, warmed at startup off the GTK thread.
- **Automatic device:** `processing-backend` now defaults to **Automatic**. Automatic exports ask the renderer for
  `auto` only when the policy allows CUDA, else `cpu` (so Automatic never fails for want of a limit); finished
  preview windows use explicit `cuda` when allowed, else `cpu`. `TIMELAPSE_BACKEND` / `TIMELAPSE_PREVIEW_BACKEND`
  still override.
- **Automatic budgets:** `proxy-disk-gib` and `render-cache-gib` default to 0 = Automatic (a quarter / half of the
  free space above the reserves); Preferences shows "Automatic · currently N GB" or a manual cap.
- **In-RAM frame cache:** decoded finished frames the user visits, LRU within `budgets().frame_cache`, released after
  three idle minutes or when the cache is discarded/cleared.
- Live check inside the guarded Flatpak scope (`qualification/test_policy_live.py`, `policy-live.json`): contained
  2 GiB scope, probe ok on the Quadro RTX 3000 (compute 7.5, driver CUDA 13.5), policy CUDA with Intel presenting,
  worker limits 4096 MiB / 4219 MiB VRAM, and the finished-frame parity tests passing with the policy's backend.
- **Not yet:** a CUDA preview window that fails is not retried on the CPU (the viewer keeps the mesh); the RAM
  cache does not shrink under memory pressure; background rendering is not yet low-priority nor paused on battery;
  the multi-architecture CUDA build (sm_52+) and nvJPEG / VA-API decode trials; the preview disk cache (5 GiB) is
  still fixed; whether systemd picks up the drop-in at next start without `daemon-reload` was not verified on a
  fresh machine (this laptop already has its own file).

### Phase 4, completion (16 December 2026)

- **GPU → CPU fallback:** `Recipe.fallback` (set from the native hook): a finished window that fails on CUDA is
  rendered again on the CPU, and later windows of that recipe stay on the CPU; only a CPU failure marks a window
  failed.
- **Background rendering yields:** finished windows run through `runner.BackgroundRunner` (`ionice -c 2 -n 7`,
  `nice -n 10`; unchanged where the tools are missing). They pause on battery (`resources.on_battery`; Preferences →
  Performance → Render on battery, key `render-on-battery`, default off), under memory pressure (PSI some avg10 >
  10 %) and when admission fails (MemAvailable − 0.5 GiB estimate < reserve); the RAM frame cache is released first.
  The status line and the Output note say "paused · on battery" / "memory is short"; rendering resumes by itself
  (rechecked every 5 s).
- **RAM frame cache** is one per process (windows share it), released when background work stops.
- **Drop-in pickup measured** (throwaway unit name, removed afterwards): a drop-in written into a new
  `app-flatpak-…-.scope.d` was *not* applied to the next new scope without `daemon-reload`, and was applied to the
  one after; `MemoryMax=40%` gave 13.28 GB on this 31 GiB machine. Hence the UI says it applies after logging out
  and back in.
- **Decode trial** (`qualification/test_decode_trial.py`, `decode-trial.json`; 24 real 4592 × 2584 JPEGs, per frame):
  CPU full 53 ms; CPU reduced-scale (today's 1/4) 37 ms; nvJPEG simple API on the Quadro 43 ms (full size, before any
  resize or copy); FFmpeg software 49 ms; **VA-API on the Intel iGPU 5.7 ms** (full size, before a GPU resize).
  Conclusion: nvJPEG is no gain over reduced-scale libjpeg-turbo here; VA-API decode is ~6× faster and decode is
  most of a CUDA finished window's 51–55 ms, so VA-API decode feeding the renderer is the next large speed-up
  (proxies, uncached frames, finished windows). Not implemented: it needs native decode integration and a
  host-memory hop from the Intel to the NVIDIA device.
- **Guarded runs:** 215 tests across the changed suites (peak 1.33 GB of the 2 GiB guard), the app suite, and the
  live CUDA policy check alone (9 tests, peak 1.2 GB). A combined run first hit the 2 GiB RSS guard: per-window RAM
  caches accumulated across test windows; fixed by the shared cache. The live CUDA check is run on its own because
  a CUDA worker plus a long GUI test process approaches the qualification cap.
- **Declined (user, 16 December):** downloading the CUDA 12.9 compiler for a compute 5.2 PTX build. The module stays
  CUDA 13 PTX for `compute_75` (Turing and newer, driver with CUDA 13.2 support); older cards and drivers get the
  CPU with the probe's explanation.
- **Still fixed by design:** the 5 GiB preview disk cache (disposable stills and analysis, user-adjustable) and the
  qualification harness's own limits.

### VA-API preview decoding (16 December 2026)

- **What:** reduced-size preview decodes (stills, playback/proxy cache windows, finished windows: everything built by
  `native.still_preview_command` with decode scale 2, 4 or 8) decode JPEGs on the Intel iGPU through VA-API. Each of
  the two decode workers downloads the full frame and area-scales it on the CPU, overlapping the next decode.
  `hardware.decode_device()` picks the Intel render node; Preferences → Performance → CPU turns it off, an `xe`
  kernel driver additionally needs the GPU safety limit (older kernels do not charge its buffers to the memory
  cgroup; i915's are), AMD and others are not qualified. `TIMELAPSE_HW_DECODE=0|<node>` overrides. `--diagnose`
  shows "Preview decode". Exports keep the CPU decode (4:2:0 surfaces would halve 4:2:2 vertical chroma).
- **Packaging:** FFmpeg 8.1.3 gains `--enable-vaapi --enable-hwaccel=mjpeg_vaapi` and the `hwdownload` filter;
  libavutil now needs `libva.so.2` and `libva-drm.so.2` (GNOME runtime) and the Intel VA-API driver extension.
  `--device=dri` was already granted. Built in the SDK from the checksum-verified local tarball in 61 s.
- **Accuracy** (`qualification/test_hw_truth.py`, `hw-truth.json`, against a full-size decode box-averaged to the
  same size): VA-API 0.64–0.69 levels mean, p99.9 9–13, versus the CPU IDCT lowres at 0.65–0.75, p99.9 10–13; against
  the CPU path a 24-frame window differs by at most 0.43 levels mean and 0.04 % in brightness. The hardware decode
  alone is within 0.45 levels of libjpeg. The Intel scaler (`scale_vaapi`) was rejected: it ignores `mode` and lands
  1.8–3.4 levels from both a box and a Lanczos reference (`hw-isolate.json`). Each worker hands over 4:2:2 like the
  CPU decode: an NV12 hand-over rendered ~1.3 % darker in the colour stage and doubled its serial cost.
- **Speed** (`test_hw_decode.py`, `test_hw_timing.py`; 4592 × 2584 4:2:2 photos, decode scale 4): a 24-frame cache
  window 19.5–21.9 ms per frame against 23.3–24.7 on the CPU (1.1–1.2×), and **CPU time 36–39 ms per frame against
  51–55 (−30 %)**. One still per process: 87 ms against 82 at 1/4 (VA-API start-up per process), 106 against 130 at
  1/2; CPU time −13 % and −31 %. The first trial's 5.7 ms (and 6.0 ms with a GPU scale) left frames on the GPU or
  used the rejected scaler; downloading a full frame from GPU memory costs ~7 ms and is now the limit. Repeat with the 4:2:2
  hand-over (17 December): windows 19.9–26.6 ms per frame against 25.1–40.2 (noisy machine), CPU time 33–51 against 62–81.
- **Open:** a faster download (streaming reads from the write-combined mapping, or `vaGetImage`) and keeping one
  VA-API device across stills in a long-lived worker would recover more. An `xe`-driven iGPU, AMD and other VA-API
  drivers are unqualified.
- **Fallback, covered:** a missing device and progressive JPEGs (refused by the hardware) continue on the CPU, for a
  still (byte-identical to the CPU decode) and for a two-worker cache window. Guarded runs: `test_hw_decode.py` (5),
  `test_hw_truth.py`, and 369 preview, playback, scrub, finished-frame, viewer and native tests with the app's own
  commands choosing the Intel node (peak 1.18 GB of the 2 GiB guard).
- **Faster download, tried (17 December):** `vaapi_bench.cpp` / `test_vaapi_bench.py` (`vaapi-bench.json`, 24 photos,
  decode finished first): FFmpeg's transfer 13.5 ms; its map path is `vaGetImage` 10.3 ms (4.8 ms of it CPU, the rest
  waiting) plus a 2 ms read from a cached buffer, so SSE4.1 streaming reads gain nothing; a direct (derived) map of the
  decode surface is refused by this driver. A third hardware worker changed nothing measurable (driver copies do not
  overlap), so two remain. Kept: the 4:2:2 hand-over above, which halves the serial colour stage (8.2 → 4.1 ms per
  frame). The download stays the limit on this iGPU; detiling an exported DMA-BUF ourselves would depend on the
  driver's tiling and compression layout and is not pursued.
- **Long-lived still worker (17 December):** stills and thumbnails go through one persistent CPU preview worker
  ([GPU_PREVIEW_WORKER.md](GPU_PREVIEW_WORKER.md#still-previews-17-december-2026)), which keeps the renderer, FFmpeg
  and the VA-API device open: a 1/4 still with VA-API takes 68 ms instead of 88 (CPU decode 78 instead of 92), output
  byte-identical. The remaining ~40 ms per still is colour management, the Lanczos resize and the 16-bit PNG hand-over.
- **8-bit display stills (17 December):** the measured remainder was mostly the PNG: the app's GdkPixbuf read alone took
  31–39 ms. Viewer stills now arrive as one 8-bit playback-cache frame
  ([GPU_PREVIEW_WORKER.md](GPU_PREVIEW_WORKER.md#8-bit-display-frames-instead-of-png)): a 1/4 still costs 38 ms instead of
  84 (render plus read), 1/2 costs 55 ms instead of 98. Stills and playback frames now show identical pixels. Two
  regressions this surfaced were fixed: background cache builds now yield the decode lock to stills and thumbnails
  (a blocking acquire cancels the build, whose window is retried), and cancelling a still stops the shared worker.

### Scrub stalls with Stabilize and several tools (18 December 2026)

**Report (user):** scrubbing with Stabilize on still hung the window, and using more than a couple of tools made the Edit
page slow overall. The installed build's watchdog logged two 3.0–3.2 s stalls while scrubbing (13:18 on 18 December);
45 of 46 samples of the GTK thread were in C under `Gio.Application.run`, not in Python, i.e. inside GTK's paint.

**Probe:** `qualification/test_probe_scrub_stall.py` (git-ignored, beside `test_docs_screenshots.py`). The real window on
the 115-frame test sequence (1600 × 1000, CPU preview backend), a timeline drag of one `seek` per 16 ms over the clip
twice, each step snapshotted and rasterised with the window's own GSK renderer (a throttled background test window
is not painted by the compositor). A 10 ms GLib tick measures main-loop stalls; a sampler records the GTK thread's
Python stack while the tick is late. Results in `probe-scrub-stall-before.json` / `-after.json`. Stabilize tracks the
default area here: largest shift 1131 × 164 px, fill zoom ×1.97. The full stack is Stabilize, Lens profile (vignetting,
fringing), Crop and Deflicker.

| Configuration | Drag (230 steps) | Paint median / max | Longest stall | Stalls > 100 ms | Time stalled |
| --- | ---: | ---: | ---: | ---: | ---: |
| No tools (Lens profile on), before | 13.7 s | 32 / 74 ms | 127 ms | 4 | 0.4 s |
| No tools, after | 10.6 s | 15 / 35 ms | 76 ms | 0 | 0 s |
| Stabilize, Stabilize selected, before | 22.7 s | 26 / 46 ms | 100 ms | 1 | 0.1 s |
| Stabilize, Stabilize selected, after | 9.2 s | 10 / 17 ms | 103 ms | 1 | 0.1 s |
| Stabilize, Warp selected (both viewers), before | 46.7 s | 39 / 60 ms | 173 ms | 193 | 24.6 s |
| Stabilize, Warp selected, after | 15.3 s | 16 / 25 ms | 104 ms | 1 | 0.1 s |
| Stabilize changed (finished frames cold), before | 46.4 s | 40 / 60 ms | 188 ms | 209 | 26.0 s |
| Stabilize changed, after | 15.1 s | 16 / 24 ms | 119 ms | 1 | 0.1 s |
| Full stack, finished frames cold, before | 44.3 s | 41 / 63 ms | 169 ms | 209 | 24.8 s |
| Full stack, cold, after | 15.3 s | 16 / 21 ms | 218 ms | 1 | 0.2 s |
| Full stack, finished frames warm, before | 42.3 s | 20 / **2141 ms** | **2266 ms** | 68 (15 > 500 ms) | 24.0 s |
| Full stack, warm, after | 15.2 s | 14 / 22 ms | 59 ms | 0 | 0 s |

Two causes, both GTK work on the main thread:

1. **The mesh stand-in.** Until a finished frame exists, a viewer whose stage has geometry draws the 3,200-triangle
   GTK mesh, one clip path and transformed texture per triangle, rebuilt for every new frame. Stabilize alone forced it
   (its shift and zoom are affine), its finished windows are re-rendered after every Stabilize change (16.5 s for 60
   frames on the CPU), and with a later tool selected the Source viewer draws it too. Stalls of 100–190 ms on every
   step add up to the "hang"; the more tools, the more often this path is on screen.
   - **Fix (`warp_preview.py`):** a stage without a Lens or Warp field and with an affine geometry is drawn as **one
     transformed texture**, exact. This covers Stabilize, Level, uniform Transform, Crop and Pan & Zoom. Where Level's
     clamped border would show (the map leaves part of the frame uncovered), the mesh is still used. Otherwise, while
     the playhead moves (`MainWindow._playhead_moving`: playing, or scrubbed within the last 150 ms), the mesh is
     **10 columns instead of 40**. The full mesh is drawn once the playhead rests. Both densities stay cached.
2. **Retained textures.** The in-RAM finished-frame cache kept every visited frame as a `GdkTexture`, and GTK keeps a
   texture's GPU copy for as long as the texture lives: hundreds of uploads stalled its renderer for up to 3.7 s.
   - **Fix (`app.py`):** the cache keeps pixbufs only and wraps the shown one in a texture, so it shares the buffer
     and costs no copy.

**Checks:** `tests/test_warp_preview_reuse.py`: the affine stage is a single texture and matches the mesh (mean
< 2 levels). Coarse while moving, full at rest, both cached; an uncovered clamped border keeps the mesh.
`tests/test_finished_frames.py`: the RAM cache holds no textures. Guarded runs of the warp, cleanup, viewer, scrub,
M3 viewer, edit-badge, workflow, compare/guides, lens, transform and framing suites pass (71 tests). `capture_area`
in `test_warp_gui.py` now waits for GTK to repaint the widget: right after playback stops it read an empty render
node while the first full mesh was being built. `test_transform_gui`, which fails on `main`, passed in this run.

**Still slow / open:**
- Finished windows take about 208 ms per frame on the CPU (51–55 ms with CUDA). After a Stabilize change the Output
  viewer shows the stand-in for that long. The stand-in no longer stalls, but it is an approximation (coarse while
  moving).
- At rest, the first full-mesh frame still costs about 100 ms (Python path building plus GSK rasterisation).
- Timing page: with an exposure tool on, every scrub step takes the full update (`_wants_exposure`), not the light path.
- The probe measures in a background test window with the harness's GSK renderer. The user's Intel iGPU in front was
  not measured directly; `hang-catch.sh` and the watchdog dump remain the field check.
