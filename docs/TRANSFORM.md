# Transform (Position, Zoom, Rotation, Flip): agreed interface

Status: approved by the user on 2026-12-15; being implemented. This is the contract shared by the model, renderer and UI work.

## User decisions

- Transform = Resolve-style **Position X/Y, Zoom X/Y (linked by default), Rotation, Flip horizontal/vertical**. There is no Opacity, Anchor point, Pitch/Yaw or keyframes; Pan & Zoom still provides motion.
- **Uncovered areas are black.** An optional **Zoom to fill** (`transform_fill`) scales just enough to hide the edges a rotation opens. New clips have it off, and migrated Level rotations have it on.
- **Fixed values per piece.** A clip has one Transform, and any piece between cuts can override it with its own full set of values.
- **Level split.** Level keeps the Horizon guide and Two-edge perspective, with its Auto fill. The manual rotation angle and both flips move to Transform. Older projects are converted when loaded and look exactly the same.

## Model (RenderSettings fields, engine.py; project.py `Transform` group like `Straighten`)

| Field | Type / default | Meaning |
|---|---|---|
| `transform_enabled` | bool = False | Inspector switch, like the other tools |
| `transform_position` | (float, float) = (0., 0.) | Offset of the image centre, in fractions of the effective canvas width/height (the crop domain, `pan_zoom.pan_zoom_domain`); each value is in [-2, 2] |
| `transform_zoom` | (float, float) = (1., 1.) | X/Y scale, each in [0.05, 20] |
| `transform_rotation` | float = 0. | Degrees in [-360, 360], with the same sign convention as `straighten_angle` (the forward matrix is (cos,-sin; sin,cos) in y-down source pixels) |
| `transform_flip_horizontal`, `transform_flip_vertical` | bool = False | Flips |
| `transform_fill` | bool = False | Extra uniform zoom that covers the canvas after Rotation (Level's auto-fill formula, rotation only) |
| `transform_pieces` | tuple[tuple[int, float, float, float, float, float, bool, bool, bool], ...] = () | Per-piece overrides `(piece_index, x, y, zoom_x, zoom_y, rotation, flip_h, flip_v, fill)`. `piece_index` indexes `TimingMap.pieces`. Entries are sorted, with unique indices, each < the piece count (`cuts.normalize` drops the rest). An override only applies while `transform_enabled` is on |

The straighten flip fields (`straighten_flip_horizontal/vertical`) are removed. `PROJECT_VERSION` becomes 20.

**Migration from version 19 and older, per clip and the default:**
- Flips move to `transform_flip_*`.
- If `straighten_mode == 'rotation'`, `straighten_horizon is None` and `straighten_angle != 0`:
  - the angle moves to `transform_rotation`, and `transform_fill` takes `straighten_auto_fill`;
  - `transform_enabled` takes `straighten_enabled`;
  - `straighten_angle` becomes 0, and `straighten_enabled` becomes False if nothing is left for Level.
- A horizon-driven angle stays in Level.

## Geometry (new module `timelapse_maker/transform.py`)

All maps are forward 3×3 row-major matrices from raw source pixels to the corrected canvas, as in straighten.py. The centre `(cx, cy)` is the crop domain's centre. `W` and `H` are the domain's width and height.

```
T = Translate(cx + x*W, cy + y*H) · Flip · Rotate(rotation) · Scale(zoom_x*fill, zoom_y*fill) · Translate(-cx, -cy)
geometry = T · straighten_matrix(settings, size)
```

This order reproduces the old Level exactly: Level's old matrix was F·Z·R, and F·R·Z equals it for a uniform zoom.

- `transform_values(settings, piece=None) -> TransformValues`: the clip's values, or that piece's override if there is one.
- `transform_matrix(settings, size, piece=None) -> 9-tuple`: T alone (identity when disabled or neutral).
- `geometry_matrix(settings, size, piece=None) -> 9-tuple`: T · straighten_matrix. **Every caller that meant "the full geometry" uses this instead of `straighten_matrix`:** native.py, preview.py, app.py viewer drawing, lens.py domain mapping and framing_pipeline.py.
- `piece_ticks(settings, frame_count) -> tuple[tuple[int, int], ...]`: `(first output tick, piece_index)` for each piece, using `timing.source_tick(timing.kept_position(piece_start))`, the same as the timeline's sections. The first tick is always 0.
- `uniform(settings) -> bool`: True when every piece uses the same values, so a single matrix is enough.
- Validation: finite values in range, a non-singular matrix, and `_no_pole`.

## Renderer

- `native.py`: when the Transform is non-neutral, `straighten_arguments` (geometry arguments) emits `--geometry-inverse` from `geometry_matrix(piece=0)`.
  - When `not uniform(settings)`, it adds `--geometry-pieces "tick:i0,...,i8;tick:i0,...,i8;..."`: each entry is a piece's first output tick and its full inverse geometry matrix.
  - A single-frame preview (`output_frame=`) passes only the matrix of the piece containing that frame, with no schedule.
- Border: `black` whenever a Transform is active, unless the transformed canvas is fully covered. That is the case when every canvas corner maps inside the source, which Zoom to fill guarantees when the position is (0, 0); then the existing `clamp` rule applies.
- `renderer.cpp`: `--geometry-pieces` selects the matrix by the output tick, the same tick that Pan & Zoom uses. Every matrix is validated (determinant, poles, footprint) before the output file is created. The CPU and CUDA paths must agree; CUDA re-uploads the 9 coefficients when the piece changes.
- Combined exports, playback caches and previews use the same arguments.

## Operations, CLI and MCP

- `apply_edit` uses the timing-style patch `{"clip": C, "transform": {...fields...}}` for clip values.
- `{"clip": C, "transform": {"piece": i, "values": {x, y, zoom_x, zoom_y, rotation, flip_horizontal, flip_vertical, fill}}}` sets an override.
- `{"clip": C, "transform": {"piece": i, "reset": true}}` removes it.
- The CLI and MCP pass the patch through, with docs/CLI.md updated.
- `cuts.py` carries `transform_pieces` through its operations:
  - `split` of piece i copies i's override to the new piece i+1 and shifts the later ones;
  - `remove_piece` drops i and shifts down;
  - `restore_cut` keeps the first merged piece's override;
  - `clear_cuts` keeps only index 0;
  - ripple, roll, slip and slide keep the indices.

## UI

- An Inspector row "Transform" in the frame family, with the icon `tm-transform-symbolic`, a rail tool and the shortcut **X**.
  - Fields: Position X/Y in canvas pixels, Zoom X/Y with a link toggle, Rotation in degrees, Flip H/V and Zoom to fill.
  - A Reset button.
  - An "Applies to" control with the choices **Whole clip** and **This piece (N of M)**. The piece is the one under the playhead. A piece with an override shows a dot in the timeline title band.
- Rail tool on the Result viewer:
  - dragging moves the Position;
  - Shift+drag rotates around the centre;
  - Ctrl+scroll zooms.
- Level loses its rotation angle field and its flips. The Horizon guide still produces Level's angle, shown read-only.
- The timeline badge kind is `transform`.
