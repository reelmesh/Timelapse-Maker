# Clean-up tools: shared interface (first version)

Status: user asked on 2026-12-16 to add the clean-up tools now and refine later. First version implemented on 2026-12-16 and committed in the 17 December checkpoint (`5029a7f`), pending user review; this is the contract between the model, native, pipeline and UI work. Deviations found while implementing are recorded under each section and in [NATIVE_RENDERER.md](NATIVE_RENDERER.md) "Clean-up flags". Scope follows the product rule: clean the photo sequence, leave grading and editing to the video editor.

Tools: **Exposure ramp** (holy-grail), **Colour drift** (white-balance drift), **Spots** (dust and hot pixels), **Stabilize**, **Denoise** (temporal). The **editor-ready output check** is a Deliver-page panel, not a tool.

## Model (RenderSettings fields in engine.py; stored in project.py's per-clip `Timing` group next to Deflicker, format 24)

| Field | Type / default | Meaning |
|---|---|---|
| `ramp_enabled` | bool = False | Smooth exposure steps caused by shutter/ISO/aperture changes, using photo metadata |
| `ramp_window` | int = 31 | Odd frame count 3–301 over which each settings step is spread |
| `ramp_nodes` | tuple[tuple[int, float], ...] = () | Exposure nodes on the ramp: `(source frame, delta EV)`, sorted by frame, unique, \|delta\| ≤ 4, at most 1,000; added in format 23 |
| `color_drift_nodes` | tuple[tuple[int, float], ...] = () | Colour drift nodes on the corrected trend: `(source frame, delta stops red−blue, + warmer)`, sorted by frame, unique, \|delta\| ≤ 2, applied as +delta/2 to red and −delta/2 to blue after the fit, cut rows neutral; added in format 24 |
| `color_drift_enabled` | bool = False | Even out frame-to-frame white-balance drift |
| `color_drift_strength` | float = 1. | 0–1 |
| `color_drift_window` | int = 25 | Odd 3–301, local fit window as Deflicker |
| `spots_enabled` | bool = False | Heal dust spots and hot pixels |
| `spots` | tuple[tuple[float, float, float], ...] = () | `(x, y, radius)` in source pixels (pixel centres at +.5), radius 0.5–200, at most 512, sorted is not required |
| `stabilize_enabled` | bool = False | Remove camera shake |
| `stabilize_smoothing` | int = 0 | 0 = Lock (remove all motion); otherwise an odd window 3–301 that keeps slow intended motion |
| `stabilize_region` | tuple[int, int, int, int] \| None = None | Analysis area in source pixels; None = centre 80 % |
| `stabilize_fill` | bool = True | Uniform zoom that hides the moving edges |
| `stabilize_nodes` | tuple[tuple[int, int, float], ...] = () | Motion nodes pinning the kept path: `(source frame, axis 0 = X / 1 = Y, delta px)`, sorted by (axis, frame), unique, \|delta\| ≤ 32768, at most 1,000; added in format 22 |
| `denoise_enabled` | bool = False | Temporal noise reduction |
| `denoise_frames` | int = 3 | 3, 5 or 7 neighbouring frames (centred) |
| `denoise_strength` | float = .5 | 0–1 |

Validation lives in `engine.validate_cleanup(settings)` and is called from `validate_settings`. Older projects load with defaults. Copying framing between clips does not carry them (they belong to Timing).

## Processing order (native)

decode → colour management → **Spots** (source raster) → exposure/**Colour drift** gains (linear light) → **Denoise** (temporal, on gain-corrected frames) → geometry with the per-frame **Stabilize** shift (lens, level, transform, warp) → Pan & Zoom → encode.

## Native renderer flags

- **Per-channel exposure curve.** `--exposure-file` also accepts magic `PTMEXPO3`, stride 24: three doubles = stops for R, G, B per decode index. `PTMEXPO1` keeps working. Each value must be finite and within ±4 stops.
- **Channel analysis.** `--analyze-luminance 1 --channels-output PATH` also writes `PTMRGB01`, stride 32 per frame: log2 linear mean of R, G, B over the region, then confidence (0–1), in the same pass.
- **Motion analysis.** `--analyze-motion 1` (standalone CPU pass, `--output` path, `--crop-*` = analysis region) writes `PTMMOTN1`, stride 24 per frame: `dx, dy, confidence` = translation in source pixels of frame i relative to frame i−1 (frame 0 is `0, 0, 1`). Phase correlation on downscaled luma with libavutil `av_tx`, sub-pixel peak.
- **Stabilize.** `--stabilize-file PATH --stabilize-start N` reads `PTMSTAB1`, stride 16: `dx, dy` per decode index. The corrected source is `S'(p) = S(p + d)`, i.e. the inverse geometry becomes `Translate(d) · inverse`. It enters the geometric path even with no other geometry. A single-frame preview uses `--stabilize-offset dx,dy` instead. Python folds the fill zoom into `--geometry-inverse`, so a stabilized job always carries a geometry inverse; the border is black when fill is off. First version: CPU only; with `--backend auto` a stabilized export runs its geometry on the CPU, and `--backend cuda` refuses it with a clear error.
- **Spots.** `--spots "x,y,r;x,y,r;..."` heals each disk on the decoded RGB16 source before exposure. Acceptance: a dark disk on a uniform ring heals to within 1 % of the ring; a linear gradient across the disk is reproduced within 2 %.
- **Denoise.** `--denoise-frames N --denoise-strength s [--denoise-breaks "i,j,..."]`: per-pixel weighted mean over the centred window, each neighbour weighted by its difference from the centre pixel (moving things are left alone). Neighbours never cross a sequence end or a break (decode index where a new piece starts). The N retained frames are admitted against `--memory-mib`; refusing is an error, never a silent skip. A single-frame still preview decodes the neighbours too: `--still-preview 1 --start <first neighbour> --frames <window, already clipped at ends, breaks and cuts> --denoise-frames N --denoise-strength s --denoise-centre K`, where K is the 0-based index of the shown frame in that window; previews pass no breaks.
- The capabilities JSON gains `"exposure_channels"`, `"spots"`, `"motion_analysis"`, `"stabilize"`, `"denoise"`.

## Python pipeline

- `ramp.py`: per-frame settings EV `S_i = log2(t_i · ISO_i / N_i²)` from `metadata.inspect_file`; missing metadata = previous frame's value (none at all → no correction, reported). Correction in stops `c_i = smooth(S)_i − S_i` (centred moving average over `ramp_window`, edges clamped). Metadata reads are cached by file signature.
- `deflicker.py`: the curve writer composes ramp + deflicker + colour drift into one `PTMEXPO3` (or `PTMEXPO1` when colour drift is off). Deflicker fits measured brightness **after** adding the ramp correction. Pixel analysis runs only when Deflicker or Colour drift needs it; ramp alone needs none. `curve_key`/`analysis_key` include the new fields. While the ramp applies, `ramp_nodes` add an offset to each kept row after the Deflicker fit: `ev_anchors(nodes, trim_start, count)` gives the anchors and `stabilize.node_delta(anchors, 0, row, count)` the delta, linear between nodes with implicit zero anchors at In and Out unless a node sits there (as for Stabilize nodes). Cut rows stay neutral and the ±4 cap holds. `curve_key` includes the nodes, so a node edit rewrites the curve without a new analysis; the Deflicker graph's corrected line (`read_graph`) reads the curve, so it includes the node offset.
- `color_drift.py`: from `PTMRGB01`, fit `log2(R/G)` and `log2(B/G)` over the window (as Deflicker), correct toward the fit scaled by strength, gains applied to R and B only (G unchanged; Deflicker owns brightness).
- `stabilize.py`: session like `ExposureSession`; cumulative path from `PTMMOTN1`, smoothed (Lock = constant first-frame position), `d_i = path_i − (smooth_i + delta_i)`, writes `PTMSTAB1`. `delta_i` comes from `stabilize_nodes` (`trimmed_nodes`, `node_delta`): linear between the nodes of one axis, with implicit zero anchors at In and Out unless a node sits there, so one node is a bump that fades to zero at both ends and two equal nodes hold that offset between them. `offsets_key` includes the nodes, so a node edit rewrites offsets without a new motion analysis; `summary['graph']` keeps the automatic kept path. Fill zoom = smallest uniform zoom so `max |d|` never shows an edge; it composes with the Transform fill.
- `native.py`: emits `--spots`, `--denoise-*` (breaks from `TimingMap` pieces) and stabilize flags; Spots/Stabilize/Denoise require the native renderer.

## Operations, CLI, MCP

`apply_edit` accepts the fields in the existing timing patch, `{"clip": C, "timing": {...fields...}}`. CLI and MCP pass it through; docs/CLI.md lists the fields.

## UI

- Inspector rows: Exposure ramp (`E`), Colour drift (`G`), Denoise (`Q`) in the time family after Deflicker; Spots (`H`), Stabilize (`K`) in the frame family. Icons `tm-ramp-`, `tm-color-drift-`, `tm-denoise-`, `tm-spots-`, `tm-stabilize-symbolic`. Timeline badges like the others.
- Spots: rail tool; click on the Source image adds a spot, drag moves it, scroll changes its radius, right-click or Delete removes it. Circles draw on Source; Result shows the healed frame. "Find hot pixels" is later.
- Stabilize: rail tool to draw the analysis area on Source; Lock/Smooth choice, smoothing, Zoom to fill, an "Analyzing…" state.
- Sub-timeline axis: every curve-panel graph (Brightness, Camera motion, Exposure ramp, Speed curve) runs over kept frames, like the main timeline: cut frames are skipped and each Trim cut is one Amber line (`retime_ui.kept_x`, `kept_at`, `draw_cuts`). Click or drag maps x straight to a kept frame.
- Exposure ramp graph (`ramp_ui.py`, in the curve panel while Exposure ramp is the tool): camera settings EV in steps (grey) and the ramped exposure including node offsets (Curve Cyan, while the ramp is applied), at least 1 EV tall. Click or drag seeks, arrows step. While the ramp is applied, exposure nodes offset the ramp: double-click (or N at the playhead) adds one on the ramp, drag it up or down, Up/Down nudge 0.1 EV (Shift 0.5), right-click / Delete removes it; each edit is one undo step and only rewrites the exposure curve (no new analysis); the Inspector Reset clears them.
- Stabilize sub-timeline (`stabilize_graph.py`, in the curve panel while Stabilize is the tool, Resolve's stabilizer graph as the reference): X and Y lanes on one pixel scale with the cumulative camera path (grey), the motion Smooth keeps (Curve Cyan; Lock keeps frame 0's position) and the shake removed shaded between them; unsure frames as Amber bands; the fill zoom the result needs (Amber above ×1.1 or when it cannot fill); the Coral playhead with a "removes X/Y px" readout. Click or drag seeks, arrows step. The X and Y toggles isolate one axis at full height (one stays shown). Motion nodes pin the kept path: double-click a lane (or N / Add node for the shown axes at the playhead) adds one where the kept path already is; drag it up or down, Up/Down nudge 1 px (Shift 10), right-click / Delete removes it; each edit is one undo step and only rewrites the offsets (no new analysis), and the Inspector Reset clears them. Data: `write_offsets` returns `summary['graph']` from `graph_points`, at most 2,048 samples, each the frame with the largest correction in its run and unsure if any frame in it is.
- Exposure ramp: graph of the settings EV steps and the smoothed ramp, with the playhead.
- Deliver page: **Editor-ready check** lists frame rate, size, codec, bit depth, chroma, colour range and duration for each output, with plain warnings (8-bit with heavy grading planned, odd sizes, fps mismatch).

## As implemented (differences from the plan above)

- Colour drift has no module of its own: its fit reuses Deflicker's in `deflicker.write_curve(color=...)`.
- `--channels-output` must sit in the same folder as `--output`. Motion confidence is the correlation peak height.
- Stabilize: the shift is applied after the inverse matrix and before Lens, `S(L(M·p + d))`; `--stabilize-*` requires `--geometry-inverse`/`--geometry-source`. The window runs the motion analysis when Stabilize is on and shows the shifted frame in Result (`_stabilize_matrix`).
- Stabilize offsets are recentred by the middle of each axis's range (one constant shift for the clip), so Zoom to fill covers half the spread of positions instead of the largest shift in either direction. Above ×1.1 the status suggests tracking something still or choosing Smooth.
- The viewer draws Stabilize as a texture placement inside the cached geometry mesh (the mesh and its clip paths stay fixed while scrubbing; rebuilding them every frame froze GTK's Vulkan renderer). It matches export exactly without Lens; with Lens the shift is applied before distortion instead of after, a sub-pixel display difference. Export is unchanged.
- Denoise breaks are piece starts **and** cut starts; strength sets a difference cutoff of strength × 4096 code values.
- Window: Exposure ramp, Colour drift and Denoise show the output preview on the Timing page (Exposure ramp puts its graph in the curve panel). Spots and Stabilize are Framing tools drawn on Source: click adds a spot (and turns Spots on), drag moves, scroll resizes the selected spot, right-click or Delete removes; drag draws the Stabilize area.
- Deliver page: the Editor-ready check (`editor_check.py`) sits under the planned files in a scroller.

## Limits of this first version

Translation-only stabilization; no automatic hot-pixel detection; no CUDA for Spots, Denoise or stabilized geometry; HIP not covered. Playback caches do not apply Spots, Denoise or Stabilize. The Framing viewers heal Spots in the still preview (the scrub cache is bypassed while Spots is on) but do not show Denoise; Colour drift and Exposure ramp show on the Timing page's output preview. Motion accuracy is tested on synthetic shifts only; speed on full-size photos is unmeasured. No pixel-quality check of the corrections on real photos yet.
