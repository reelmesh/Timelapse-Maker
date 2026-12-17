"""Local stdio MCP adapter; the SDK owns framing and protocol negotiation."""
from __future__ import annotations

import argparse
import base64
from contextlib import asynccontextmanager
import json
from pathlib import Path
import signal
import sys
from typing import Annotated, Literal

from . import VERSION


def argument_models():
    from pydantic import ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, create_model

    _SESSION = {"session_id": (StrictStr, ...)}
    _EDIT = {**_SESSION, "expected_revision": (Annotated[StrictInt, Field(ge=0)], ...)}
    _VIEW = {**_EDIT, "expected_view_revision": (Annotated[StrictStr, Field(min_length=1)], ...)}
    viewer_patch = create_model("GuiViewerPatch", __config__=ConfigDict(extra="forbid", strict=True),
                                workspace=(Literal["Sequences", "Framing", "Timing"], None),
                                clip_id=(Annotated[StrictStr, Field(min_length=1)], None),
                                frame=(Annotated[StrictInt, Field(ge=0)], None),
                                view=(Literal["source", "output"], None),
                                zoom=(Literal["fit", "actual", "in", "out"], None),
                                pan=(Annotated[list[StrictFloat | StrictInt], Field(min_length=2, max_length=2)], None))
    _JOB = {"job_id": (StrictStr, ...)}
    _PRESET = {"name": (StrictStr, ...), "directory": (StrictStr | None, None)}
    _INPUTS = {
        "gui_inspect": ("Inspect an explicitly configured running GUI, including project and viewer revisions. Independent project sessions are unchanged.", {}),
        "gui_edit": ("Apply one shared project edit to the running GUI using its session and revision, with undo. Uses the project_edit patch contract, including exclusive framing_transfer with source, targets and tools.", {**_EDIT, "patch": (dict, ...)}),
        "gui_history": ("Undo or redo one running-GUI project change using its current revision.", {**_EDIT, "action": (Literal["undo", "redo"], ...)}),
        "gui_viewer": ("Control the running viewer using project and viewer revisions. Choose exactly one of workspace, clip_id, frame, zoom, pan. Optional view (source/output) applies only to zoom/pan.", {**_VIEW, "patch": (viewer_patch, ...)}),
        "gui_capture": ("Capture the displayed running-GUI source/output image as a bounded PNG, requiring current project and viewer revisions. This captures display pixels, not native export precision.", {**_VIEW, "view": (Literal["source", "output"], ...)}),
        "gui_file": ("Run a GUI file operation and poll gui_operation for completion. New/open/import require discard:true for unsaved changes. Open/import require path; save defaults to the current path. relink_review requires path for the new root and review:{old_path:...}; relink requires the returned review and explicit choices.", {
            **_EDIT, "action": (Literal["new", "open", "import", "save", "relink_review", "relink"], ...),
            "path": (StrictStr | None, None), "overwrite": (StrictBool, False), "discard": (StrictBool, False),
            "review": (dict | None, None), "choices": (dict[StrictStr, StrictStr] | None, None)}),
        "gui_playback": ("Start or stop running-GUI playback. Inspect the viewer for asynchronous preparation state.", {
            **_EDIT, "action": (Literal["start", "stop"], ...)}),
        "gui_export": ("Start or cancel the running GUI's export; poll gui_operation for completion. Export stops playback and never restarts it.", {
            **_EDIT, "action": (Literal["start", "cancel"], ...), "overwrite": (StrictBool, False)}),
        "gui_operation": ("Inspect a GUI file/export operation by its returned ID, including completion or failure.", {
            "operation_id": (Annotated[StrictStr, Field(min_length=1)], ...)}),
        "preferences_get": ("Read application preferences and their revision. Remembered folders must be within the configured file scope.", {}),
        "preferences_set": ("Atomically validate and update application preferences using their current revision. This does not change project history. Remembered input/output folders require read/write scope respectively.", {
            "expected_revision": (StrictStr, ...), "patch": (dict, ...)}),
        "capabilities": ("Inspect supported operations, limits and file scope.", {}),
        "project_create": ("Create a project; optionally scan and select an input folder.", {
            "input_folder": (StrictStr | None, None), "output_folder": (StrictStr, "")}),
        "project_open": ("Open a saved project within the permitted roots.", {"path": (StrictStr, ...)}),
        "project_inspect": ("Inspect project edits, revision and persisted clip IDs.", _SESSION),
        "project_scan": ("Scan or import a folder without accepting a stale project revision.", {
            **_EDIT, "input_folder": (StrictStr | None, None)}),
        "project_edit": ("Apply project and per-clip framing/timing edits using the current revision.", {
            **_EDIT, "patch": (dict, Field(description="Partial edit object. Allowed keys: settings, output_folder, combine_sequences, select, view, clip, crop, timing, pan_zoom, straighten, transform, warp, lens, markers, framing_transfer. framing_transfer must be the only top-level key, with source (clip selector), targets (nonempty array of other clip selectors), and tools (nonempty unique array: crop, pan_zoom, straighten, transform, warp, lens; transform copies clip values, not piece overrides). It copies current source settings to selected online targets in one undo step; geometry requires equal source dimensions, and target lens compatibility is validated. settings/crop/timing/pan_zoom/straighten/transform/warp/lens use the corresponding fields shown by project_inspect; omitted fields are preserved. clip targets crop/timing/pan_zoom/straighten/transform/warp/lens/markers. markers takes exactly one action: {\"add\":[F,...]}, {\"remove\":[F,...]}, {\"set\":[F,...]} or {\"clear\":true}; F is a zero-based source frame (add/set need the clip online and frames within 0..frame_count-1); markers do not affect rendering. pan_zoom accepts pan_zoom_enabled, pan_zoom_start and pan_zoom_end [x,y,width,height] in stored source pixels, and pan_zoom_motion (linear or ease_in_out); alternatively use only {\"swap\":true} to exchange endpoints in one undo step. End framing is held during the final hold. straighten accepts straighten_enabled, straighten_mode, straighten_angle, straighten_horizon, straighten_edge_a, straighten_edge_b and straighten_auto_fill (Level). Mode is rotation or perspective; angle is -45 to 45 degrees. Guides are [x1,y1,x2,y2] in source pixels or null. Horizon-only edits derive angle; angle-only edits clear the horizon. Bypass retains guide values. transform accepts transform_enabled, transform_position [x,y] (fractions of the crop/source canvas, -2..2), transform_zoom [x,y] (0.05..20), transform_rotation (-360..360 degrees, Level's sign), transform_flip_horizontal, transform_flip_vertical and transform_fill (booleans); or exclusively {\"piece\":P,\"values\":{x,y,zoom_x,zoom_y,rotation,flip_horizontal,flip_vertical,fill}} (partial; overrides piece P, 0..n-1) or {\"piece\":P,\"reset\":true}; piece edits need the clip online. Uncovered canvas is black; project_inspect clips report transform values and piece overrides. warp accepts warp_enabled, warp_columns and warp_rows (integer cells 2..16), warp_influence and warp_diffusion (0..1), and warp_points (up to 256 unique [u,v,dx,dy] anchors; 0<u,v<1, -0.5<=dx,dy<=0.5). Empty points reset the mesh; grid changes retain anchors and edges remain pinned. Actual-source validation rejects unsupported folds before rendering. lens accepts lens_profile (compatible calibration snapshot from frame_inspect, or null to clear), lens_manual_enabled (boolean), lens_manual_amount (-0.25..0.25), lens_distortion_strength, lens_vignetting_strength and lens_tca_strength (0..2, 1 = calibrated), lens_vignetting_enabled, lens_tca_enabled and lens_auto_scale (booleans). Profiles interpolate between calibrated focal lengths like Lensfun; vignetting needs the photo's aperture. Profile and manual correction are independent; manual bypass retains its amount. Missing metadata never guesses a profile. Per-clip timing accepts trim_cuts (sorted, separate [start,end) zero-based source ranges removed between trim_start and trim_end) and trim_splits (source frames that start a new piece); moving trim_start/trim_end alone refits existing cuts. Alternatively one exclusive cut action: {\"split\":F}, {\"remove_piece\":F} (a head or tail piece moves In/Out instead), {\"restore_cut\":F} (cut containing or ending at F), {\"clear_cuts\":true}, {\"ripple\":{\"boundary\":B,\"side\":\"in\"|\"out\",\"delta\":D}} (move one side of an edit point; clip length changes), {\"roll\":{\"boundary\":B,\"delta\":D}} (shift an inner cut or split; length unchanged), {\"slip\":{\"piece\":P,\"delta\":D}} (piece P shows source frames shifted by D in place; neighbouring gaps or In/Out absorb it) or {\"slide\":{\"piece\":P,\"delta\":D}} (move inner piece P between its neighbours, which gain and lose D frames); F is a zero-based source frame, edit points B are 0 (In) .. n (Out) with 1..n-1 between pieces, pieces P are 0..n-1, D is clamped to the nearest valid frame, and the clip must be online. select is an ordered list and view is one clip or null. Clip selectors accept persisted clip IDs, complete reference objects or 1-based inspected indices."))}),
        "project_save": ("Save atomically; replacing an unrelated file requires overwrite permission.", {
            **_EDIT, "path": (StrictStr | None, None), "overwrite": (StrictBool, False)}),
        "project_history": ("Undo or redo one project edit.", {**_EDIT, "action": (Literal["undo", "redo"], ...)}),
        "project_relink_review": ("Review source replacement candidates without changing the project. Return complete, partial, ambiguous or unverified matches and a review token.", {
            **_EDIT, "old_path": (StrictStr, ...), "new_path": (StrictStr, ...)}),
        "project_relink": ("Apply explicitly selected complete candidates from a current review. Recheck sources and preserve clip IDs and edits; saving remains separate.", {
            **_EDIT, "review": (dict, Field(description="The review object returned by project_relink_review.")),
            "choices": (dict[StrictStr, StrictStr], Field(description="Map each selected clip UUID to its candidate directory. Partial and unverified candidates cannot be applied."))}),
        "project_close": ("Close a project session and release its retained history.", _SESSION),
        "crop_preset_list": ("List built-in ratios and independent saved crop snapshots. The library directory must be inside a readable root; listing never creates it.", {
            "directory": (StrictStr | None, None)}),
        "crop_preset_save": ("Save the clip's explicit source-pixel crop and ratio lock as an independent named snapshot. Does not change project history. The library must be writable.", {
            **_EDIT, **_PRESET, "clip_id": (StrictStr, ...), "overwrite": (StrictBool, False)}),
        "crop_preset_apply": ("Apply a built-in ratio or saved crop snapshot as one undo step, preserving unrelated edits. Stored bounds must fit the source; saving the project remains separate.", {
            **_EDIT, **_PRESET, "clip_id": (StrictStr, ...)}),
        "crop_preset_remove": ("Remove a validated saved crop preset and return name/contents for Undo. Built-ins cannot be removed.", _PRESET),
        "crop_preset_restore": ("Restore name/contents returned by crop_preset_remove. Never overwrites a subsequently created preset.", {
            **_PRESET, "contents": (Annotated[StrictStr, Field(max_length=8192)], ...)}),
        "delivery_preset_list": ("List built-in and saved delivery presets. Listing never creates the library; saved files require read scope.", {
            "directory": (StrictStr | None, None)}),
        "delivery_preset_save": ("Save this revision's delivery settings independently of project history. Library requires write scope; replacing a preset requires overwrite.", {
            **_EDIT, **_PRESET, "overwrite": (StrictBool, False)}),
        "delivery_preset_apply": ("Apply a delivery preset as one undo step, preserving filenames, destinations and creative edits. Built-ins need no library access. Project save remains separate.", {
            **_EDIT, **_PRESET}),
        "delivery_preset_remove": ("Remove a saved delivery preset and return a validated restore receipt. Built-ins are immutable.", _PRESET),
        "delivery_preset_restore": ("Restore a delivery-preset removal receipt without replacing any later preset. Library requires write scope.", {
            **_PRESET, "contents": (Annotated[StrictStr, Field(max_length=65536)], ...)}),
        "render_validate": ("Check a snapshot's sources, output paths and native first-frame/output contracts without rendering. Poll job_status; full source decoding is not validated.", {
            **_EDIT, "output_folder": (StrictStr | None, None), "overwrite": (StrictBool, False), "name_template": (Annotated[StrictStr, Field(max_length=200)] | None, Field(None, description="Export file name template for this run only, e.g. \"{prefix} – {sequence}\" (tokens: prefix, sequence, folder, codec, fps, size) or \"legacy\". Combined exports use only {prefix}. Omit to use the export-name-template preference."))}),
        "render_start": ("Start an export snapshot; poll job_status and use job_cancel to cancel.", {
            **_EDIT, "output_folder": (StrictStr | None, None), "overwrite": (StrictBool, False), "name_template": (Annotated[StrictStr, Field(max_length=200)] | None, Field(None, description="Export file name template for this run only, e.g. \"{prefix} – {sequence}\" (tokens: prefix, sequence, folder, codec, fps, size) or \"legacy\". Combined exports use only {prefix}. Omit to use the export-name-template preference."))}),
        "timeline_inspect": ("Inspect checked clip boundaries/counts including holds in the project's timeline mode. Optional clip_id inspects one checked clip; output_frame resolves a zero-based timeline tick without changing selection or project state.", {
            **_EDIT, "clip_id": (StrictStr | None, None),
            "output_frame": (Annotated[StrictInt, Field(ge=0)] | None, None)}),
        "lens_catalog": ("List bundled camera names; supply one exact camera name to list compatible lenses. No project edits.", {"camera": (StrictStr | None, None)}),
        "frame_inspect": ("Read source metadata and compatible lens_profiles calibration snapshots for a zero-based source frame without changing the project. Missing matches include lens_profile_unavailable_reason; frame_inspect itself never changes the project (folder import may auto-apply a detected profile when the lens-auto-apply preference is on). Optional lens_selection:{camera,lens,focal} explicitly selects a catalog override and centered sensor-crop geometry when needed; returns selected_lens_profile without editing. Apply that snapshot with project_edit or gui_edit lens.lens_profile.", {
            **_EDIT, "clip_id": (StrictStr, ...), "source_index": (Annotated[StrictInt, Field(ge=0)], 0), "lens_selection": (dict | None, None)}),
        "frame_preview": ("Prepare one source/output frame; poll job_status for metadata and a PNG. Supply exactly one clip_id or timeline:true; timeline uses global output ticks in the project's current mode and returns timeline_position alongside local metadata. Optional region [x,y,width,height] inspects stored source pixels at full resolution, source view only.", {
            **_EDIT, "clip_id": (StrictStr | None, None), "timeline": (StrictBool, False),
            "output_frame": (Annotated[StrictInt, Field(ge=0)], 0),
            "view": (Literal["source", "output"], "output"),
            "region": (Annotated[list[StrictInt], Field(min_length=4, max_length=4)] | None, None)}),
        "job_status": ("Inspect progress, bounded logs, result paths, errors and available preview pixels.", _JOB),
        "job_cancel": ("Cancel a running job and inspect its current state.", _JOB),
    }
    arguments = {name: create_model(f"{name}Arguments", __config__=ConfigDict(extra="forbid", strict=True), **fields)
                 for name, (_, fields) in _INPUTS.items()}
    return arguments, _INPUTS


def create_server(service):
    import anyio
    from mcp.server.lowlevel import Server
    from mcp.types import CallToolResult, ImageContent, ListToolsResult, TextContent, Tool

    arguments_models, inputs = argument_models()
    tools = [Tool(name=name, description=description, input_schema=arguments_models[name].model_json_schema())
             for name, (description, _) in inputs.items()]
    concurrency = anyio.Semaphore(4)

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield service
        finally:
            with anyio.CancelScope(shield=True):
                await anyio.to_thread.run_sync(service.close)

    async def list_tools(_context, _params):
        return ListToolsResult(tools=tools)

    async def call_tool(context, params):
        async with concurrency:
            return await dispatch(context, params)

    async def dispatch(_context, params):
        try:
            if params.name not in arguments_models:
                raise ValueError(f"Unknown tool: {params.name}")
            validated = arguments_models[params.name].model_validate(params.arguments or {})
            arguments = validated.model_dump()
            if params.name == "gui_viewer":
                arguments["patch"] = validated.patch.model_dump(exclude_unset=True)
            result = await anyio.to_thread.run_sync(service.call, params.name, arguments)
            capture = None
            if params.name == "gui_capture":
                from .gui_bridge import capture_png
                capture_png(result)
                result = dict(result)
                capture = result.pop("png_base64")
            content = [TextContent(text=json.dumps(result))]
            if capture is not None:
                content.append(ImageContent(data=capture, mime_type="image/png"))
            if params.name == "job_status":
                preview = await anyio.to_thread.run_sync(service.jobs.preview_image, arguments["job_id"])
                if preview is not None:
                    content.append(ImageContent(data=base64.b64encode(preview).decode("ascii"), mime_type="image/png"))
            return CallToolResult(content=content, structured_content=result)
        except Exception as error:
            result = {"error": {"type": type(error).__name__, "message": str(error)}}
            return CallToolResult(content=[TextContent(text=json.dumps(result))], structured_content=result, is_error=True)

    return Server("Timelapse Maker", version=VERSION, lifespan=lifespan,
                  instructions="Project sessions are independent of any running GUI. Only gui_* tools attach through an explicitly configured local GUI bridge. Inspect GUI project and viewer revisions before using those tools. Use project revisions for edits. Clip IDs persist in saved projects; session and job IDs belong to their process. Poll jobs before reading outputs.",
                  on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(service):
    import anyio
    from mcp.server.stdio import stdio_server

    server = create_server(service)

    async def stop_on_signal(scope):
        with anyio.open_signal_receiver(signal.SIGTERM, signal.SIGINT) as signals:
            async for _signum in signals:
                scope.cancel()
                return

    async with stdio_server() as (read, write):
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(stop_on_signal, tasks.cancel_scope)
            try:
                await server.run(read, write, server.create_initialization_options())
            finally:
                tasks.cancel_scope.cancel()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Run Timelapse Maker's local stdio MCP server.")
    parser.add_argument("--read-root", type=Path, action="append", default=[], help="Additional permitted source/project folder (repeatable).")
    parser.add_argument("--write-root", type=Path, action="append", required=True, help="Permitted output/project folder, also readable (repeatable).")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Private cache directory inside a write root.")
    parser.add_argument("--gui-socket", type=Path, help="Explicit private Unix socket of an opted-in running GUI.")
    args = parser.parse_args(argv)
    service = None
    try:
        import anyio
        from mcp.server.lowlevel import Server  # Verify the optional SDK before opening a service.
        from .automation import AutomationService
        service = AutomationService(args.read_root, args.write_root, args.cache_dir, gui_socket=args.gui_socket)
        anyio.run(serve, service)
    except ImportError:
        print("MCP requires the optional SDK: python -m pip install 'mcp>=2.3,<3'", file=sys.stderr)
        return 1
    except (OSError, ValueError, RuntimeError) as error:
        print(f"Cannot run MCP server: {error}", file=sys.stderr)
        return 1
    finally:
        if service is not None:
            service.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
