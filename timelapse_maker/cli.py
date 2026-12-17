"""Headless command-line adapter for the shared project and export operations."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import sys

from ._storage import atomic_write_bytes
from .engine import delivery_profiles
from .presets import (EXPORT_BUILTINS, export_values, list_export_presets, apply_delivery_preset,
                      save_delivery_preset, remove_export_preset, restore_export_preset)
from .crop_presets import (CROP_BUILTINS, apply_crop_preset, list_crop_presets,
                           remove_crop_preset, restore_crop_preset, save_clip_crop_preset)
from .operations import ProjectSession, apply_edit as _edit, import_folder, scan_project, preview_target, timeline_inspect, lens_catalog, with_lens_selection
from .metadata import inspect_frame
from .preferences import read_preferences, update_preferences
from .preview import frame_preview
from .project import SequenceRef
from .relink import apply_relink, capture_sources, review_relink
from .rendering import render_project
from .runner import FFmpegRunner


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Edit and render Timelapse Maker projects without a display.",
                                     epilog="--diagnose alone prints a sanitized hardware report for bug reports.")
    parser.add_argument("--json", action="store_true", help="Write structured results; progress goes to stderr.")
    commands = parser.add_subparsers(dest="command", required=True)
    for action in ("inspect", "edit", "history", "viewer", "capture", "file", "playback", "export", "operation"):
        command = commands.add_parser("gui-" + action, help=f"{action.capitalize()} an explicitly opted-in running GUI.")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        command.add_argument("--socket", required=True, type=Path)
        command.add_argument("--read-root", type=Path, action="append", default=[])
        command.add_argument("--write-root", type=Path, action="append", required=True)
        if action not in {"inspect", "operation"}:
            command.add_argument("--session", required=True)
            command.add_argument("--expected-revision", required=True, type=int)
        if action in {"viewer", "capture"}:
            command.add_argument("--expected-view-revision", required=True)
        if action in {"edit", "viewer"}:
            command.add_argument("--patch", required=True, help="JSON patch file within a read root, or - for stdin.")
        if action == "history":
            command.add_argument("--action", required=True, choices=("undo", "redo"))
        if action == "file":
            command.add_argument("--action", required=True, choices=("new", "open", "import", "save", "relink_review", "relink"))
            command.add_argument("--path", help="Project, import folder or replacement root; save defaults to the current path.")
            command.add_argument("--overwrite", action="store_true")
            command.add_argument("--discard", action="store_true", help="Explicitly discard unsaved changes for new/open.")
            command.add_argument("--review", help="Scoped JSON file: relink review, or {old_path:...} for relink_review.")
            command.add_argument("--choices", help="Scoped JSON file mapping clip UUIDs to replacement folders.")
        if action in {"playback", "export"}:
            command.add_argument("--action", required=True, choices=("start", "stop" if action == "playback" else "cancel"))
        if action == "export":
            command.add_argument("--overwrite", action="store_true")
        if action == "operation":
            command.add_argument("--operation-id", required=True)
        if action == "capture":
            command.add_argument("--view", required=True, choices=("source", "output"))
            command.add_argument("--destination", required=True, type=Path)
            command.add_argument("--overwrite", action="store_true")
    catalog = commands.add_parser("lens-catalog", help="List bundled camera names, or compatible lenses for a camera.")
    catalog.add_argument("--camera", help="Exact camera name returned by lens-catalog.")
    catalog.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    profiles = commands.add_parser("delivery-profiles", help="List supported software delivery profiles and pixel formats.")
    profiles.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    for name in ("preferences-get", "preferences-set"):
        command = commands.add_parser(name, help="Read or update application preferences (independent of projects).")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "preferences-set":
            command.add_argument("--patch", required=True, help="JSON preference patch file, or - to read stdin.")
            command.add_argument("--expected-revision", help="Revision from preferences-get for a guarded update.")
    for action in ("list", "remove", "restore", "save", "apply"):
        command = commands.add_parser("crop-preset-" + action, help=f"{action.capitalize()} independent crop presets.")
        command.add_argument("--preset-dir", type=Path, help="Crop preset library (defaults to the application config folder).")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if action in {"save", "apply"}:
            command.add_argument("path", type=Path, help="Project file (.tlmaker).")
            command.add_argument("--clip", required=True, help="Persisted clip UUID from inspect --json.")
        if action in {"remove", "save", "apply"}:
            command.add_argument("--name", required=True)
        if action == "save":
            command.add_argument("--overwrite", action="store_true")
        if action == "restore":
            command.add_argument("--record", required=True, type=Path, help="JSON receipt from crop-preset-remove --json; never replaces a later preset.")
        if action == "remove":
            command.description = "Remove a saved crop preset and always print its JSON restore receipt. Retain stdout to undo removal."
    for action in ("list", "remove", "restore", "save", "apply"):
        command = commands.add_parser("delivery-preset-" + action, help=f"{action.capitalize()} delivery presets.")
        command.add_argument("--preset-dir", type=Path, help="Delivery preset library (defaults to the application config folder).")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if action in {"save", "apply"}:
            command.add_argument("path", type=Path, help="Project file (.tlmaker).")
        if action in {"remove", "save", "apply"}:
            command.add_argument("--name", required=True)
        if action == "save":
            command.add_argument("--overwrite", action="store_true")
        if action == "restore":
            command.add_argument("--record", required=True, type=Path, help="JSON receipt from delivery-preset-remove --json; never replaces a later preset.")
        if action == "remove":
            command.description = "Remove a saved delivery preset and always print its JSON restore receipt. Retain stdout to undo removal."
    for name, help_text in (("scan", "List sequences in a folder and its immediate children."),
                            ("create", "Create a project, optionally importing a folder."),
                            ("inspect", "Read a project and list available/offline clips."),
                            ("timeline-inspect", "Inspect mode-aware clip boundaries and output-frame navigation."),
                            ("frame-inspect", "Read source metadata and discover exact compatible lens profiles."),
                            ("frame-preview", "Write a bounded source/output frame preview as RGB48 PNG."),
                            ("edit", "Apply a JSON edit and save the project."),
                            ("relink-review", "Review replacement media without changing the project."),
                            ("relink", "Apply selected verified replacements and save the project."),
                            ("validate", "Check a saved project's export without rendering."),
                            ("render", "Render the selected clips of a saved project.")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("path", type=Path, help="Image folder." if name == "scan" else "Project file (.tlmaker).")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "create":
            command.add_argument("--input", type=Path, help="Import and select all detected sequences.")
        if name in {"create", "render", "validate"}:
            command.add_argument("--output", type=Path, help="Output folder (render/validate override is not saved).")
            command.add_argument("--overwrite", action="store_true",
                                 help="Check with replacement allowed; validation never replaces files." if name == "validate"
                                 else "Explicitly allow replacing existing files.")
        if name in {"render", "validate"}:
            command.add_argument("--name-template", help="Export file name template for this run, e.g. \"{prefix} – {sequence}\" "
                                 "(tokens: {prefix} {sequence} {folder} {codec} {fps} {size}) or \"legacy\". "
                                 "Combined exports use only {prefix}. Default: the export-name-template preference.")
        if name == "edit":
            command.add_argument("--patch", required=True, help="JSON edit file, or - to read stdin. Exclusive framing_transfer object accepts source (clip selector), targets (array of selectors) and tools (unique array: crop, pan_zoom, straighten, transform, warp, lens; transform copies clip values, not piece overrides). All selected targets update atomically; geometry requires matching source dimensions. Per-clip pan_zoom accepts pan_zoom_enabled, pan_zoom_start/end [x,y,width,height], pan_zoom_motion, or exclusively {\"swap\":true}. Per-clip straighten (Level) accepts straighten_enabled/mode/angle/horizon/edge_a/edge_b/auto_fill; guides are [x1,y1,x2,y2] in source pixels. Per-clip transform accepts transform_enabled, transform_position [x,y] (fractions of the crop/source canvas, -2..2), transform_zoom [x,y] (0.05..20), transform_rotation (-360..360 degrees, Level's sign), transform_flip_horizontal, transform_flip_vertical and transform_fill (booleans); or exclusively {\"piece\":P,\"values\":{x,y,zoom_x,zoom_y,rotation,flip_horizontal,flip_vertical,fill}} (partial; overrides piece P, 0..n-1) or {\"piece\":P,\"reset\":true}; piece edits need the clip online. Per-clip warp accepts warp_enabled/columns/rows/influence/diffusion/points; points are normalized [u,v,dx,dy], and [] resets the mesh. Per-clip lens accepts lens_profile (snapshot from frame-inspect or null), lens_manual_enabled, lens_manual_amount (-0.25..0.25), lens_distortion_strength, lens_vignetting_strength and lens_tca_strength (0..2), lens_vignetting_enabled, lens_tca_enabled and lens_auto_scale (booleans). Per-clip timing accepts trim_cuts (sorted, separate [start,end) zero-based source ranges removed between trim_start and trim_end) and trim_splits (source frames that start a new piece); moving trim_start/trim_end alone refits existing cuts. Alternatively one exclusive cut action: {\"split\":F}, {\"remove_piece\":F} (a head or tail piece moves In/Out instead), {\"restore_cut\":F} (cut containing or ending at F), {\"clear_cuts\":true}, {\"ripple\":{\"boundary\":B,\"side\":\"in\"|\"out\",\"delta\":D}} (move one side of an edit point; clip length changes), {\"roll\":{\"boundary\":B,\"delta\":D}} (shift an inner cut or split; length unchanged), {\"slip\":{\"piece\":P,\"delta\":D}} (piece P shows source frames shifted by D in place; neighbouring gaps or In/Out absorb it) or {\"slide\":{\"piece\":P,\"delta\":D}} (move inner piece P between its neighbours, which gain and lose D frames); F is a zero-based source frame, edit points B are 0 (In) .. n (Out) with 1..n-1 between pieces, pieces P are 0..n-1, D is clamped to the nearest valid frame, and the clip must be online. Per-clip markers take exactly one action: {\"add\":[F,...]}, {\"remove\":[F,...]}, {\"set\":[F,...]} or {\"clear\":true}, with zero-based source frames F.")
        if name == "frame-inspect":
            command.add_argument("--clip", required=True, help="Persisted clip UUID from inspect --json.")
        if name == "timeline-inspect":
            command.add_argument("--clip", help="Inspect only this checked clip; defaults to the project's current mode.")
            command.add_argument("--output-frame", type=int, help="Resolve this zero-based output tick.")
        if name == "frame-inspect":
            command.add_argument("--source-index", type=int, default=0, help="Zero-based source frame index (default 0).")
            command.add_argument("--camera", help="Explicit catalog camera override; requires --lens and --focal. Opts into centered sensor-crop geometry when needed.")
            command.add_argument("--lens", help="Explicit compatible lens name from lens-catalog --camera.")
            command.add_argument("--focal", type=float, help="Calibrated focal length in mm for the explicit lens selection.")
        if name == "frame-preview":
            target = command.add_mutually_exclusive_group(required=True)
            target.add_argument("--clip", help="Persisted clip UUID from inspect --json.")
            target.add_argument("--timeline", action="store_true", help="Use global output ticks in the project's current timeline mode.")
            command.add_argument("--output", required=True, type=Path, help="PNG destination; source files cannot be replaced.")
            command.add_argument("--overwrite", action="store_true", help="Explicitly allow replacing an existing preview.")
            command.add_argument("--output-frame", type=int, default=0, help="Zero-based output tick using the project's timing edits.")
            command.add_argument("--source", action="store_true", help="Inspect source pixels without crop/delivery/exposure edits.")
            command.add_argument("--region", nargs=4, type=int, metavar=("X", "Y", "WIDTH", "HEIGHT"),
                                 help="Full-resolution stored-source pixel region, source view only; maximum 1152 by 1152.")
        if name == "relink-review":
            command.add_argument("--old", required=True, help="Missing source directory or root recorded in the project.")
            command.add_argument("--candidate", required=True, help="Replacement folder to inspect, including immediate children.")
        if name == "relink":
            command.add_argument("--review", required=True, type=Path, help="JSON review from relink-review --json.")
            command.add_argument("--choices", required=True, type=Path, help="JSON object mapping selected clip UUIDs to candidate directories.")
        if name in {"render", "validate", "frame-preview"}:
            command.add_argument("--cache-dir", type=Path, help="Export analysis/preflight scratch folder.")
    commands.add_parser("mcp", help="Run the local stdio MCP server (optional MCP SDK).")
    return parser


def _emit(value, structured, *, validation=False):
    if structured:
        print(json.dumps(value))
    elif "values" in value:
        for key, item in value["values"].items():
            print(f"{key}: {item}")
        print(f"revision: {value['revision']}")
    elif "token" in value:
        print("Relink review; no project changes saved. Use --json to retain the review for applying choices.")
        for clip in value["clips"]:
            ref = clip["reference"]
            print(f"{clip['clip_id']}: {ref['directory']}/{ref['prefix']} ({clip['status']})")
            for candidate in clip["candidates"]:
                print(f"  {candidate['directory']} ({candidate['status']})")
    elif "spans" in value:
        print(f"{value['mode']} timeline: {value['output_frames']} frames at {value['output_fps']:g} fps; {value['duration']:g} seconds.")
        for span in value["spans"]:
            print(f"{span['clip_id']}: [{span['start_frame']}, {span['end_frame']}) including {span['hold_frames']} hold frames")
        if "position" in value:
            print(json.dumps(value["position"]))
    elif "clips" in value:
        print(f"{len(value['clips'])} clips; revision {value['revision']}.")
        for index, clip in enumerate(value["clips"], 1):
            ref = clip["reference"]
            state = "selected" if clip["selected"] else "excluded"
            availability = f"{clip['frame_count']} frames" if clip["available"] else "offline"
            print(f"{index}: {ref['directory']}/{ref['prefix']} ({state}, {availability})")
    elif "error" in value:
        print(value["error"]["message"], file=sys.stderr)
    elif "source_path" in value:
        for key, item in value.items():
            print(f"{key}: {item}")
    elif "presets" in value:
        for preset in value["presets"]:
            print(preset["name"])
    else:
        print(value["message"])
        for path in value.get("planned" if validation else "completed", []):
            print(f"Planned: {path}" if validation else path)
        for item in value.get("unchecked", ()):
            print(f"Not checked: {item}")


def _preview_replaces_source(project, sequences, destination):
    if any(destination == frame.resolve() for seq in sequences for frame in seq.frames):
        return True
    for clip in project.clips:
        ref = clip.reference
        if clip.source is not None:
            if any(destination == (Path(ref.directory) / name).resolve() for name, _ in clip.source.frames):
                return True
        elif destination.parent == Path(ref.directory).resolve():
            name = destination.name
            if name.startswith(ref.prefix) and name.endswith(ref.suffix):
                number = name[len(ref.prefix):-len(ref.suffix)]
                if number.isascii() and number.isdecimal() and len(number) >= ref.digits and int(number) >= ref.first_number:
                    return True
    return False


def _gui_command(args):
    from .access import FileScope
    from .gui_bridge import MAX_MESSAGE_BYTES, capture_png, gui_request

    scope = FileScope(args.read_root, args.write_root)
    action = args.command.removeprefix("gui-")
    arguments = {}
    if action not in {"inspect", "operation"}:
        arguments.update(session_id=args.session, expected_revision=args.expected_revision)
    if action in {"viewer", "capture"}:
        arguments["expected_view_revision"] = args.expected_view_revision
    json_inputs = {"patch": args.patch} if action in {"edit", "viewer"} else {}
    if action == "file":
        arguments.update(path=args.path, overwrite=args.overwrite, discard=args.discard, review=None, choices=None)
        json_inputs = {key: getattr(args, key) for key in ("review", "choices") if getattr(args, key) is not None}
    for key, path in json_inputs.items():
        if path == "-":
            raw = sys.stdin.read(MAX_MESSAGE_BYTES + 1)
        else:
            with scope.read(path).open(encoding="utf-8") as stream:
                raw = stream.read(MAX_MESSAGE_BYTES + 1)
        if len(raw.encode("utf-8")) > MAX_MESSAGE_BYTES:
            raise ValueError(f"GUI {key} exceeds 4 MiB.")
        arguments[key] = json.loads(raw)
    if action in {"history", "file", "playback", "export"}:
        arguments["action"] = args.action
    if action == "export":
        arguments["overwrite"] = args.overwrite
    if action == "operation":
        arguments["operation_id"] = args.operation_id
    if action == "capture":
        destination = scope.write(args.destination)
        if destination.suffix.lower() != ".png":
            raise ValueError("GUI captures require a .png destination.")
        snapshot = gui_request(args.socket, "inspect", {}, scope)["project"]
        project = snapshot["project"]
        source_dirs = [Path(clip["reference"]["directory"]).resolve() for clip in snapshot["clips"]]
        if project.get("input_folder"):
            source_dirs.append(Path(project["input_folder"]).resolve())
        if (any(destination.is_relative_to(folder) for folder in source_dirs)
                or snapshot.get("path") and destination == Path(snapshot["path"]).resolve()):
            raise ValueError("GUI capture cannot overwrite a project or write inside source folders.")
        arguments["view"] = args.view
    result = gui_request(args.socket, action, arguments, scope)
    if action == "capture":
        atomic_write_bytes(destination, capture_png(result), overwrite=args.overwrite)
        result = {key: value for key, value in result.items() if key != "png_base64"}
        result["destination"] = str(destination)
    return result


def _diagnose() -> str:
    """Hardware, drivers, budgets and the newest stall dump, sanitized for a GitHub issue."""
    from . import hardware
    extra, contained = {}, False
    try:
        from .resources import budgets, read_memory
        memory = read_memory()
        contained = hardware.gpu_contained(memory)
        extra = {**{f"memory.{k}": v for k, v in vars(memory).items()}, **{f"budget.{k}": v for k, v in vars(budgets(memory)).items()}}
    except Exception as error:  # a diagnostic must still print when one reader fails
        extra = {"memory": f"unavailable ({error})"}
    try:
        preference = read_preferences().get("values", {}).get("processing-backend", "auto")
    except Exception:
        preference = "auto"
    gpus, probe = hardware.detect_gpus(), hardware.cuda_probe()
    policy = hardware.choose(gpus, probe, contained=contained, preference=preference if preference in {"cpu", "cuda"} else "auto")
    decode = hardware.decode_device(preference)
    return hardware.diagnose_report(gpus, probe, policy, {"processing-backend preference": preference,
                                                          "Preview decode": f"{decode} (VA-API)" if decode else "CPU", **extra})


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--diagnose"]:
        print(_diagnose(), end="")
        return 0
    if argv and argv[0] == "mcp":
        try:
            from .mcp_server import main as mcp_main
        except ModuleNotFoundError as error:
            print(f"MCP support requires the optional MCP SDK ({error.name} is missing). "
                  "Install mcp>=2.3,<3 in this Python environment.", file=sys.stderr)
            return 1
        return mcp_main(argv[1:])
    args = _parser().parse_args(argv)
    try:
        if args.command.startswith("gui-"):
            _emit(_gui_command(args), True)
            return 0
        if args.command == "lens-catalog":
            _emit(lens_catalog(args.camera), args.json)
            return 0
        if args.command == "delivery-profiles":
            _emit({"profiles": delivery_profiles()}, args.json)
            return 0
        if args.command in {"preferences-get", "preferences-set"}:
            if args.command == "preferences-get":
                result = read_preferences()
            else:
                raw = sys.stdin.read() if args.patch == "-" else Path(args.patch).expanduser().read_text(encoding="utf-8")
                result = update_preferences(json.loads(raw), expected_revision=args.expected_revision)
            _emit(result, args.json)
            return 0
        if args.command == "crop-preset-list":
            _emit({"presets": [{"name": name, "ratio": ratio, "builtin": True} for name, ratio in CROP_BUILTINS.items()]
                              + list_crop_presets(args.preset_dir)}, args.json)
            return 0
        if args.command == "crop-preset-remove":
            contents = remove_crop_preset(args.name, args.preset_dir)
            _emit({"name": args.name, "contents": contents, "message": "Crop preset removed. Retain this JSON receipt to restore it."}, True)
            return 0
        if args.command == "crop-preset-restore":
            with args.record.expanduser().open("rb") as stream:
                raw = stream.read(16385)
            if len(raw) > 16384:
                raise ValueError("Crop preset restore receipt exceeds 16 KiB.")
            record = json.loads(raw)
            if not isinstance(record, dict) or not {"name", "contents"} <= record.keys():
                raise ValueError("Choose a crop preset removal receipt.")
            restored = restore_crop_preset(record["name"], record["contents"], args.preset_dir)
            _emit({"path": str(restored), "message": "Crop preset restored."}, args.json)
            return 0
        if args.command == "delivery-preset-list":
            _emit({"presets": [{"name": name, "settings": export_values(settings), "builtin": True} for name, settings in EXPORT_BUILTINS.items()]
                              + list_export_presets(args.preset_dir)}, args.json)
            return 0
        if args.command == "delivery-preset-remove":
            contents = remove_export_preset(args.name, args.preset_dir)
            _emit({"name": args.name, "contents": contents, "message": "Delivery preset removed. Retain this JSON receipt to restore it."}, True)
            return 0
        if args.command == "delivery-preset-restore":
            with args.record.expanduser().open("rb") as stream:
                raw = stream.read(131073)
            if len(raw) > 131072:
                raise ValueError("Delivery preset restore receipt exceeds 128 KiB.")
            record = json.loads(raw)
            if not isinstance(record, dict) or not {"name", "contents"} <= record.keys():
                raise ValueError("Choose a delivery preset removal receipt.")
            restored = restore_export_preset(record["name"], record["contents"], args.preset_dir)
            _emit({"path": str(restored), "message": "Delivery preset restored."}, args.json)
            return 0
        path = args.path.expanduser().resolve()
        if args.command in {"scan", "create"}:
            session = ProjectSession()
            source = path if args.command == "scan" else args.input
            if source is not None:
                project, sequences = import_folder(session.current, source.expanduser().resolve())
                session.commit(capture_sources(project, sequences))
                session.set_catalog(sequences)
            if args.command == "create":
                if args.output is not None:
                    session.commit(replace(session.current, output_folder=str(args.output.expanduser().resolve())))
                session.save(path, overwrite=args.overwrite)
        else:
            session = ProjectSession.open(path)
            if args.command not in {"relink-review", "relink", "delivery-preset-save", "delivery-preset-apply"}:
                sequences = scan_project(session.current)
                session.commit(capture_sources(session.current, sequences))
                session.set_catalog(sequences)
        if args.command == "relink-review":
            report = review_relink(session.current, str(Path(args.old).expanduser().absolute()),
                                   str(Path(args.candidate).expanduser().absolute()))
            _emit(report, args.json)
            return 0
        if args.command == "relink":
            review = json.loads(args.review.expanduser().read_text(encoding="utf-8"))
            choices = json.loads(args.choices.expanduser().read_text(encoding="utf-8"))
            project = apply_relink(session.current, review, choices)
            known = set(project.known_refs())
            sequences = [seq for seq in scan_project(project) if SequenceRef.of(seq) in known]
            session.commit(project)
            session.set_catalog(sequences)
            session.save()
        if args.command == "edit":
            raw = sys.stdin.read() if args.patch == "-" else Path(args.patch).expanduser().read_text(encoding="utf-8")
            _edit(session, json.loads(raw))
            session.save()
        if args.command == "crop-preset-save":
            saved = save_clip_crop_preset(session, args.clip, args.name, args.preset_dir, overwrite=args.overwrite)
            _emit({"path": str(saved), "message": "Independent crop preset saved."}, args.json)
            return 0
        if args.command == "crop-preset-apply":
            apply_crop_preset(session, args.clip, args.name, args.preset_dir)
            session.save()
        if args.command == "delivery-preset-save":
            saved = save_delivery_preset(session, args.name, args.preset_dir, overwrite=args.overwrite)
            _emit({"path": str(saved), "message": "Independent delivery preset saved."}, args.json)
            return 0
        if args.command == "delivery-preset-apply":
            apply_delivery_preset(session, args.name, args.preset_dir)
            session.save()
        if args.command == "timeline-inspect":
            _emit(timeline_inspect(session.current, session.sequences,
                                  clip_id=args.clip, output_frame=args.output_frame), args.json)
            return 0
        if args.command == "frame-inspect":
            selection = None
            if any(value is not None for value in (args.camera, args.lens, args.focal)):
                if any(value is None for value in (args.camera, args.lens, args.focal)):
                    raise ValueError("Explicit lens selection requires --camera, --lens and --focal together.")
                selection = {"camera": args.camera, "lens": args.lens, "focal": args.focal}
            metadata = inspect_frame(session.current, session.sequences, args.clip, args.source_index)
            _emit(with_lens_selection(metadata, selection), args.json)
            return 0
        if args.command == "frame-preview":
            sequence, output_frame, position = preview_target(
                session, clip_id=args.clip, output_frame=args.output_frame, timeline=args.timeline)
            destination = args.output.expanduser().resolve()
            if destination.suffix.lower() != ".png":
                raise ValueError("Frame previews must use a .png destination.")
            if destination == path or _preview_replaces_source(session.current, session.sequences, destination):
                raise ValueError("A preview cannot replace a source frame or project.")
            if destination.exists() and not args.overwrite:
                raise ValueError("Preview already exists; use --overwrite to replace it.")
            cache = args.cache_dir or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "timelapse-maker" / "preview"
            runner = FFmpegRunner()
            previous = signal.signal(signal.SIGINT, lambda *_args: runner.cancel())
            try:
                metadata, image = frame_preview(session.current, sequence, cache.expanduser().resolve(), runner,
                    output_frame=output_frame, view="source" if args.source else "output", region=args.region,
                    log=lambda text: print(text, file=sys.stderr))
                if runner._cancelled.is_set():
                    raise KeyboardInterrupt
                if position is not None:
                    metadata["timeline_position"] = position
                atomic_write_bytes(destination, image, overwrite=args.overwrite)
            except Exception:
                if runner._cancelled.is_set():
                    raise KeyboardInterrupt from None
                raise
            finally:
                signal.signal(signal.SIGINT, previous)
            _emit({**metadata, "destination": str(destination)}, args.json)
            return 0
        if args.command not in {"render", "validate"}:
            _emit(session.inspect(), args.json)
            return 0

        output = args.output if args.output is not None else session.current.output_folder
        if not str(output).strip():
            raise ValueError("Choose an output folder in the project or with --output.")
        output = Path(output).expanduser().resolve()
        cache = args.cache_dir or Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "timelapse-maker" / "export-analysis"
        runner = FFmpegRunner()

        def status(phase, index, count, name, frame=0, total=None):
            event = {"phase": phase, "index": index, "count": count, "name": name, "frame": frame, "total": total}
            print(json.dumps(event) if args.json else f"{phase} {index}/{count}: {name} ({frame}/{total or '?'})", file=sys.stderr)

        previous = signal.signal(signal.SIGINT, lambda *_args: runner.cancel())
        try:
            result = render_project(session.current, session.sequences, output, runner, cache.expanduser().resolve(),
                                    overwrite=args.overwrite, validate_only=args.command == "validate", name_template=args.name_template,
                                    status=status, log=lambda text: print(text, file=sys.stderr))
        finally:
            signal.signal(signal.SIGINT, previous)
        _emit({"success": result.success, "completed": [str(item) for item in result.completed], "failed": str(result.failed) if result.failed else None,
               "planned": [str(item) for item in result.planned], "unchecked": list(result.unchecked),
               "cancelled": result.cancelled, "message": result.message}, args.json, validation=args.command == "validate")
        return 130 if result.cancelled else (0 if result.success else 1)
    except KeyboardInterrupt:
        _emit({"error": {"type": "Cancelled", "message": "Operation cancelled."}}, args.json)
        return 130
    except (OSError, ValueError, RuntimeError, TypeError) as error:
        _emit({"error": {"type": type(error).__name__, "message": str(error)}}, args.json)
        return 1

