"""Headless command-line adapter for the shared project and export operations."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import signal
import sys

from . import photo_export, queue_commands, resolve_handoff, review_commands, video_convert, video_inspect
from ._storage import atomic_write_bytes
from .engine import delivery_profiles
from .presets import (EXPORT_BUILTINS, export_values, list_export_presets, apply_delivery_preset,
                      save_delivery_preset, remove_export_preset, restore_export_preset)
from .crop_presets import (CROP_BUILTINS, apply_crop_preset, list_crop_presets,
                           remove_crop_preset, restore_crop_preset, save_clip_crop_preset)
from .operations import (ProjectSession, add_folder, apply_edit as _edit, import_folder, scan_project, project_version,
                         preview_target, timeline_inspect, lens_catalog, with_lens_selection)
from .metadata import inspect_frame
from .preferences import read_preferences, update_preferences
from .preview import frame_preview
from .project import SequenceRef
from .project_library import list_templates, template_action
from .relink import apply_relink, capture_sources, review_relink
from .rendering import OutputReview, _directory_id, _output_identity, render_project, review_outputs
from .runner import FFmpegRunner
from .source_changes import extend_sources, review_sources
from .versions import VersionLimits


def _parser() -> argparse.ArgumentParser:
    def upgrade_option(command):
        command.add_argument("--allow-upgrade", action="store_true",
                             help="Keep a versioned copy before replacing an older project with this format.")

    parser = argparse.ArgumentParser(description="Edit and render Timelapse Maker projects without a display.",
                                     epilog="--diagnose alone prints a sanitized hardware report for bug reports.")
    parser.add_argument("--json", action="store_true", help="Write structured results; progress goes to stderr.")
    commands = parser.add_subparsers(dest="command", required=True)
    photo_export.add_arguments(commands)
    video_inspect.add_arguments(commands)
    video_convert.add_arguments(commands)
    queue_commands.add_arguments(commands)
    review_commands.add_arguments(commands)
    handoff = commands.add_parser('resolve-handoff', help='Review a Resolve folder. Repeat with its token to publish it.')
    handoff.add_argument('path', type=Path, help='Project file (.tlmaker).')
    handoff.add_argument('--destination', type=Path, required=True, help='New folder below a writable parent.')
    handoff.add_argument('--edition', choices=resolve_handoff.EDITIONS, default='free')
    handoff.add_argument('--profile', choices=tuple(resolve_handoff.PROFILES), default='prores')
    handoff.add_argument('--no-proxies', action='store_true', help='Skip matching proxy MOV files.')
    handoff.add_argument('--photos', action='store_true', help='Include corrected PNG files for each output frame.')
    interchange = handoff.add_mutually_exclusive_group()
    interchange.add_argument('--format', action='append', choices=resolve_handoff.FORMATS,
                             help='Repeat for each trial assembly format. Defaults to all three.')
    interchange.add_argument('--no-interchange', action='store_true', help='Omit trial assembly files.')
    handoff.add_argument('--full-verification', action='store_true', help='Decode every movie frame during verification.')
    handoff.add_argument('--token', help='Approve exactly the reviewed project, sources, settings and destination.')
    handoff.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    studio = commands.add_parser('resolve-import', help='Preview a published handoff for an empty Resolve Studio bin.')
    studio.add_argument('folder', type=Path, help='Published handoff folder, including manifest.json.')
    studio.add_argument('--edition', choices=resolve_handoff.EDITIONS, default='free')
    studio.add_argument('--local-permission', action='store_true',
                        help='Confirm local scripting permission and allow contact with running Resolve Studio.')
    studio.add_argument('--token', help='Token for the reviewed files, project and empty bin.')
    studio.add_argument('--confirm', action='store_true', help='Import the reviewed masters into the current bin.')
    studio.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
    for action in ('list', 'save', 'review', 'apply'):
        command = commands.add_parser('template-' + action, help=f'{action.capitalize()} reusable project templates.')
        command.add_argument('--json', action='store_true', default=argparse.SUPPRESS)
        command.add_argument('--directory', type=Path, help='Project template library folder.')
        if action != 'list':
            command.add_argument('path', type=Path, help='Project file (.tlmaker).')
            command.add_argument('--name', required=True)
        if action in ('review', 'apply'):
            command.add_argument('--delivery-only', action='store_true', help='Skip tool corrections.')
        if action == 'apply':
            command.add_argument('--token', required=True, help='Token from template-review for these settings.')
            command.add_argument('--save-as', type=Path, required=True, help='New project file for the reviewed settings.')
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
            command.add_argument("--action", required=True, choices=("new", "open", "import", "add", "save", "relink_review", "relink"))
            upgrade_option(command)
            command.add_argument("--path", help="Project, import folder or replacement root; save defaults to the current path.")
            command.add_argument("--overwrite", action="store_true")
            command.add_argument("--discard", action="store_true", help="Allow unsaved changes to be discarded or an existing source to be replaced on import.")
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
        if action == "apply":
            upgrade_option(command)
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
        if action == "apply":
            upgrade_option(command)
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
                            ("add-folder", "Append independent sequences to an existing project."),
                            ("review-sources", "Check existing photos and preview the timing of appended frames."),
                            ("extend-sources", "Extend selected recorded sources after review."),
                            ("bridge-takes", "Join two numbered takes across a gap in a new, independent folder."),
                            ("package", "Review a portable package or consolidated copy, then copy with the review token."),
                            ("versions", "List protected snapshots, previous saves and undo counts."),
                            ("snapshot", "Keep a named copy of this project revision."),
                            ("compare-version", "Compare a saved version with the current project."),
                            ("restore-version", "Restore an entire version or selected parameter groups as a new edit."),
                            ("undo", "Undo one saved history step."),
                            ("redo", "Redo one saved history step."),
                            ("inspect", "Read a project and list available/offline clips."),
                            ("timeline-inspect", "Inspect mode-aware clip boundaries and output-frame navigation."),
                            ("frame-inspect", "Read source metadata and discover exact compatible lens profiles."),
                            ("frame-preview", "Write a bounded source/output frame preview as RGB48 PNG."),
                            ("edit", "Apply a JSON edit, including an exclusive duplicate_edit clip selector, and save."),
                            ("relink-review", "Review replacement media without changing the project."),
                            ("relink", "Apply selected verified replacements and save the project."),
                            ("validate", "Check a saved project's export without rendering."),
                            ("render", "Render the selected clips of a saved project.")):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("path", type=Path, help="Image folder." if name == "scan" else "Project file (.tlmaker).")
        command.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
        if name == "create":
            command.add_argument("--input", type=Path, help="Import and select all detected sequences.")
        if name == "add-folder":
            command.add_argument("--input", type=Path, required=True, help="Add new sequences from this folder.")
        if name == "extend-sources":
            command.add_argument("--review", required=True, type=Path, help="JSON file from review-sources --json.")
            command.add_argument("--clip", required=True, action="append", help="Source clip UUID. Repeat for more.")
        if name == "bridge-takes":
            from .gap_bridge import METHODS
            command.add_argument("--left", required=True, help="Original clip UUID before the gap.")
            command.add_argument("--right", required=True, help="Original clip UUID after the gap.")
            command.add_argument("--destination", required=True, type=Path, help="New folder outside original photo folders.")
            command.add_argument("--method", choices=METHODS, required=True)
            command.add_argument("--token", help="Confirm the reviewed copy and project edit.")
            target = command.add_mutually_exclusive_group()
            target.add_argument("--save", action="store_true", help="Save the new edit to this project.")
            target.add_argument("--save-as", type=Path, help="Save the new edit in a separate project.")
            upgrade_option(command)
        if name == "package":
            command.add_argument("--destination", required=True, type=Path, help="New folder below a writable parent.")
            command.add_argument("--consolidate", action="store_true", help="Use fixed media paths in an editable project.")
            command.add_argument("--proxy-root", action="append", metavar="DIR",
                                 help="Add complete portable proxy bundles. Repeat for up to nine cache directories.")
            command.add_argument("--quality", choices=("low", "medium", "high"), default="medium")
            command.add_argument("--token", help="Copy only if the reviewed project and destination still match.")
        if name == "snapshot":
            command.add_argument("--name", required=True, help="Name for the protected snapshot.")
        if name in {"compare-version", "restore-version"}:
            command.add_argument("--id", required=True, help="Version identifier from versions.")
            command.add_argument("--clip", help="Persisted clip UUID for parameter comparison or restoration.")
        if name == "restore-version":
            command.add_argument("--parameter", action="append", help="Changed group from compare-version. Repeat for more groups.")
            command.add_argument("--save-as", type=Path, help="Write a new project file, preserving both earlier versions.")
        if name in {"create", "add-folder", "edit", "relink", "extend-sources", "restore-version", "undo", "redo"}:
            upgrade_option(command)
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
            command.add_argument("--patch", required=True, help="JSON edit file, or - to read stdin. Use an exclusive variant action to select, duplicate, proxy, remove, detach, reset, move, rename or configure an output. Use tool_transfer for Edit tools with source, targets and tools in one exclusive patch. Exclusive framing_transfer object accepts source (clip selector), targets (array of selectors) and tools (unique array: crop, pan_zoom, straighten, transform, warp, lens; transform copies clip values, not piece overrides). All selected targets update atomically; geometry requires matching source dimensions. Per-clip pan_zoom accepts pan_zoom_enabled, pan_zoom_start/end [x,y,width,height], pan_zoom_motion, or exclusively {\"swap\":true}. Per-clip straighten (Level) accepts straighten_enabled/mode/angle/horizon/edge_a/edge_b/auto_fill; guides are [x1,y1,x2,y2] in source pixels. Per-clip transform accepts transform_enabled, transform_position [x,y] (fractions of the crop/source canvas, -2..2), transform_zoom [x,y] (0.05..20), transform_rotation (-360..360 degrees, Level's sign), transform_flip_horizontal, transform_flip_vertical and transform_fill (booleans); or exclusively {\"piece\":P,\"values\":{x,y,zoom_x,zoom_y,rotation,flip_horizontal,flip_vertical,fill}} (partial; overrides piece P, 0..n-1) or {\"piece\":P,\"reset\":true}; piece edits need the clip online. Per-clip warp accepts warp_enabled/columns/rows/influence/diffusion/points; points are normalized [u,v,dx,dy], and [] resets the mesh. Per-clip lens accepts lens_profile (snapshot from frame-inspect or null), lens_manual_enabled, lens_manual_amount (-0.25..0.25), lens_distortion_strength, lens_vignetting_strength and lens_tca_strength (0..2), lens_vignetting_enabled, lens_tca_enabled and lens_auto_scale (booleans). Per-clip timing accepts trim_cuts (sorted, separate [start,end) zero-based source ranges removed between trim_start and trim_end) and trim_splits (source frames that start a new piece); moving trim_start/trim_end alone refits existing cuts. Alternatively one exclusive cut action: {\"split\":F}, {\"remove_piece\":F} (a head or tail piece moves In/Out instead), {\"restore_cut\":F} (cut containing or ending at F), {\"clear_cuts\":true}, {\"ripple\":{\"boundary\":B,\"side\":\"in\"|\"out\",\"delta\":D}} (move one side of an edit point; clip length changes), {\"roll\":{\"boundary\":B,\"delta\":D}} (shift an inner cut or split; length unchanged), {\"slip\":{\"piece\":P,\"delta\":D}} (piece P shows source frames shifted by D in place; neighbouring gaps or In/Out absorb it) or {\"slide\":{\"piece\":P,\"delta\":D}} (move inner piece P between its neighbours, which gain and lose D frames); F is a zero-based source frame, edit points B are 0 (In) .. n (Out) with 1..n-1 between pieces, pieces P are 0..n-1, D is clamped to the nearest valid frame, and the clip must be online. Per-clip markers take exactly one action: {\"add\":[F,...]}, {\"remove\":[F,...]}, {\"set\":[F,...]} or {\"clear\":true}, with zero-based source frames F.")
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
                                 help="Inspect up to 1152 by 1152 output pixels at full resolution. With --source, use stored photo coordinates.")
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
    elif "jobs" in value:
        queue_commands.print_result(value)
    elif "findings" in value or "adjustments" in value:
        review_commands.print_result(value)
    elif 'bin' in value and 'token' in value:
        print(f"Resolve Studio {value['version']} · {value['project']} · {value['bin']}")
        for master in value['masters']:
            print(master)
        print(f"Use --confirm --token {value['token']} to import these masters.")
    elif 'masters' in value and 'token' in value:
        print(resolve_handoff.movie_label(value))
        if value['proxies']:
            print(resolve_handoff.movie_label(value, proxy=True))
        print(f"{value['photos']:,} corrected photos · {value['verification']} verification")
        print(f"{value['frames']:,} frames · {value['rate']} fps · {value['timecode']} · "
              f"about {value['estimated_bytes'] / 1024**2:,.1f} MiB plus a 5 GiB reserve")
        for warning in value['warnings']:
            print(warning)
        print(f"Review token · {value['token']}")
    elif 'missing' in value and 'token' in value:
        print(f"{value['first']} → {value['last']} · {value['missing']:,} missing · {value['frames']:,} photos")
        print(value['explanation'])
        print(f"{value['destination']} · {value['required_bytes'] / 1024**2:,.1f} MiB plus a 5 GiB reserve")
        print("The new take starts excluded from delivery. Existing takes stay unchanged.")
        print(f"Confirm with --token {value['token']} and either --save or --save-as NEW.tlmaker")
    elif "required_bytes" in value and "unique_photos" in value:
        print(f"{value['unique_photos']:,} original files · {value['proxy_bundles']:,} proxy bundles · "
              f"{value['required_bytes'] / 1024**2:,.1f} MiB required plus a 5 GiB reserve.")
        print(f"Project · {value['project_path']}")
        print(f"Review token · {value['token']}")
    elif "templates" in value:
        for name in value["templates"]:
            print(name)
    elif "template" in value:
        report = value['template']
        settings = report['settings']
        print(f"{settings['codec_id']} · {settings['scale']} · {settings['output_fps']:g} fps")
        for issue in report['issues']:
            print(f"{issue['clip_id']} · {issue['error'] or issue['warning']}")
        if report['compatible']:
            print(f"Review token · {report['token']}")
        else:
            print("Incompatible corrections. Review again with --delivery-only to skip them.")
    elif "versions" in value:
        print(f"{value['undo']} undo steps · {value['redo']} redo steps")
        for item in value["versions"]:
            print(f"{item['id']} · {item['kind']} · {item['label']}")
    elif "snapshot" in value:
        print(f"Saved snapshot {value['snapshot']['label']} · {value['snapshot']['id']}")
    elif "comparison" in value:
        print("Changed fields · " + (", ".join(value["comparison"]["changed"]) or "None"))
        print("Restorable parameters · " + (", ".join(value["comparison"]["parameters"]) or "None"))
        if value["save_as_required"]:
            print("The file changed on disk. Save a separate copy before restoring.")
    elif "values" in value:
        for key, item in value["values"].items():
            print(f"{key}: {item}")
        print(f"revision: {value['revision']}")
    elif "token" in value and "old_path" not in value:
        print("Photo review. Use --json to keep the report for a later extension.")
        for clip in value["clips"]:
            print(f"{clip['clip_id']} · {clip['status']} · {clip['appended']} appended · "
                  f"{len(clip['missing'])} missing · {len(clip['changed'])} changed · {len(clip['gaps'])} gaps")
            for effect in clip["effects"]:
                print(f"  {effect['clip_id']} · {effect['output_frames']} → {effect['new_output_frames']} output frames")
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
        for variant in value.get('variants', ()):
            active = "Active" if variant['id'] == value['active_variant'] else "Output"
            print(f"{active} · {variant['name']} · {variant['kind']} · {variant['id']}")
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


def _review_png(destination, project_path, overwrite):
    """Bind replacement permission to the file present before the capture starts."""
    directory = destination.parent
    review = OutputReview('', (destination,), (_output_identity(destination),),
                          directory, _directory_id(directory), project_path)
    if review.check(0):
        if not overwrite:
            raise FileExistsError('Preview already exists. Use --overwrite to replace it.')
        if not destination.is_file():
            raise ValueError('Choose a regular PNG file.')
    return review


def _matches_source(destination, frames):
    # A source can be a symbolic link to an output outside its own folder.
    linked = destination.exists() and destination.stat().st_nlink > 1
    return any(destination == frame.resolve() or linked and frame.exists() and frame.samefile(destination)
               for frame in frames)


def _preview_replaces_source(project, sequences, destination):
    physical = {SequenceRef.of(seq).source_ref: seq.frames for seq in sequences}
    for clip in project.clips:
        ref = clip.reference
        if ref.instance_id:
            continue
        if clip.source is not None:
            if ref not in physical:
                physical[ref] = tuple(Path(ref.directory) / name for name, _ in clip.source.frames)
        elif destination.parent == Path(ref.directory).resolve():
            name = destination.name
            if name.startswith(ref.prefix) and name.endswith(ref.suffix):
                number = name[len(ref.prefix):-len(ref.suffix)]
                if number.isascii() and number.isdecimal() and len(number) >= ref.digits and int(number) >= ref.first_number:
                    return True
    return _matches_source(destination, (frame for frames in physical.values() for frame in frames))


def _check_capture_target(snapshot, destination):
    project = snapshot['project']
    folders = {Path(clip['reference']['directory']) for clip in snapshot['clips']}
    if project.get('input_folder'):
        folders.add(Path(project['input_folder']))
    frames = (Path(clip['reference']['directory']) / name for clip in project.get('clips', ())
              if clip.get('source') for name, _ in clip['source']['frames'])
    if (any(destination.is_relative_to(folder.resolve()) for folder in folders)
            or snapshot.get('path') and destination == Path(snapshot['path']).resolve()
            or _matches_source(destination, frames)):
        raise ValueError('GUI capture cannot overwrite a project or source frame, or write inside source folders.')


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
        arguments.update(path=args.path, overwrite=args.overwrite, discard=args.discard, review=None, choices=None,
                         allow_upgrade=args.allow_upgrade)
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
        _check_capture_target(snapshot, destination)
        review = _review_png(destination, snapshot.get('path'), args.overwrite)
        arguments["view"] = args.view
    result = gui_request(args.socket, action, arguments, scope)
    if action == "capture":
        _check_capture_target(snapshot, destination)
        atomic_write_bytes(destination, capture_png(result), overwrite=review.check(0))
        result = {key: value for key, value in result.items() if key != "png_base64"}
        result["destination"] = str(destination)
    return result


def _diagnose() -> str:
    """Hardware, drivers, budgets and the newest stall dump, sanitized for a GitHub issue."""
    from . import hardware
    extra, contained = {}, False
    try:
        from .resources import budgets, profile, read_memory
        memory = read_memory()
        contained = hardware.gpu_contained(memory)
        extra = {**{f"memory.{k}": v for k, v in vars(memory).items()}, **{f"budget.{k}": v for k, v in vars(budgets(memory, profile())).items()}}
    except Exception as error:  # a diagnostic must still print when one reader fails
        extra = {"memory": f"unavailable ({error})"}
    try:
        preference = read_preferences().get("values", {}).get("processing-backend", "auto")
    except Exception:
        preference = "auto"
    preference = os.environ.get('TIMELAPSE_BACKEND') or preference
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
        if args.command == "inspect-video":
            return video_inspect.dispatch(args, _emit)
        if args.command == 'resolve-import':
            from .resolve_scripting import import_masters, review_import
            if args.confirm != (args.token is not None):
                raise ValueError('Use --confirm and --token together after reviewing the import.')
            if args.confirm:
                if args.edition != 'studio':
                    raise ValueError('Direct import requires Resolve Studio.')
                result = import_masters(args.folder, token=args.token, confirmed=True,
                                        local_permission=args.local_permission)
            else:
                result = review_import(args.folder, edition=args.edition,
                                       local_permission=args.local_permission).summary()
            _emit(result, args.json)
            return 0
        if args.command == "convert-video":
            return video_convert.dispatch(args, _emit)
        if args.command.startswith('queue-') and args.command not in ('queue-review', 'queue-add'):
            return queue_commands.dispatch(args, _emit)
        if args.command == "template-list":
            _emit({"templates": list_templates(args.directory)}, args.json)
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
                session.save(path, overwrite=args.overwrite, allow_upgrade=args.allow_upgrade)
        else:
            # Inspectors report the current document only. Skip undo files and desktop preferences.
            inspecting = args.command in {"inspect", "timeline-inspect", "frame-inspect"}
            session = ProjectSession.open(path, limits=VersionLimits(history=0) if inspecting else None)
            if session.file.warning:
                print(session.file.warning, file=sys.stderr)
            if args.command in {"versions", "snapshot", "compare-version", "restore-version"}:
                action = {"versions": "list", "snapshot": "snapshot", "compare-version": "compare",
                          "restore-version": "restore"}[args.command]
                save_as = getattr(args, "save_as", None)
                result = project_version(session, action, name=getattr(args, "name", None),
                    version_id=getattr(args, "id", None), clip_id=getattr(args, "clip", None),
                    parameters=getattr(args, "parameter", None), save_as=save_as)
                if action != "restore":
                    _emit(result, args.json)
                    return 0
                if save_as is None:
                    session.save(allow_upgrade=args.allow_upgrade)
            elif args.command in {"undo", "redo"}:
                if not getattr(session, "can_" + args.command):
                    raise ValueError(f"No saved step available to {args.command}.")
                getattr(session, args.command)()
                known = set(session.current.known_refs())
                session.set_catalog([seq for seq in scan_project(session.current) if SequenceRef.of(seq) in known])
                session.save(allow_upgrade=args.allow_upgrade)
            elif args.command == "add-folder":
                project, sequences = add_folder(session.current, args.input)
                session.set_catalog(sequences, project=project)
                session.save(allow_upgrade=args.allow_upgrade)
            elif args.command == 'bridge-takes':
                from contextlib import contextmanager
                from .gap_bridge import publish_bridge, review_bridge
                known = set(session.current.known_refs())
                sequences = tuple(seq for seq in scan_project(session.current) if SequenceRef.of(seq) in known)
                plan = review_bridge(session.current, sequences, args.left, args.right, args.destination,
                                     method=args.method)
                if args.token is None:
                    _emit(plan.summary(), args.json)
                    return 0
                if args.token != plan.token:
                    raise ValueError('The take review changed. Review sources and destination again.')
                if not args.save and args.save_as is None:
                    raise ValueError('Choose --save or --save-as NEW.tlmaker to keep the joined take.')
                target = args.save_as.expanduser().absolute() if args.save_as else None
                def check_target():
                    if not target:
                        session.file.check_bound_save(allow_upgrade=args.allow_upgrade)
                    elif (os.path.lexists(target) or target.suffix != '.tlmaker' or not target.parent.is_dir()
                          or target.resolve() == plan.destination or not os.access(target.parent, os.W_OK | os.X_OK)):
                        raise ValueError('Choose a new .tlmaker file outside the new take folder.')
                @contextmanager
                def publication(candidate, catalog):
                    check_target()
                    session.set_catalog(catalog, project=candidate)
                    session._validate_catalog()
                    yield
                check_target()
                project, _ = publish_bridge(plan, publication=publication)
                try:
                    session.save(target, allow_upgrade=args.allow_upgrade)
                except (OSError, ValueError, RuntimeError) as error:
                    raise ValueError(f'Joined photos kept at {plan.destination}. Check the project save. {error}') from error
                _emit(dict(message='Joined take saved and excluded from delivery.', path=str(session.file.path),
                           clip_id=project.clips[-1].id, completed=[str(plan.destination)]), args.json)
                return 0
            elif args.command not in {"relink-review", "relink", "review-sources", "extend-sources",
                                      "delivery-preset-save", "delivery-preset-apply"}:
                sequences = scan_project(session.current)
                session.commit(capture_sources(session.current, sequences))
                session.set_catalog(sequences)
        if args.command in ('queue-review', 'queue-add'):
            return queue_commands.dispatch(args, _emit, session)
        if args.command in ('review-photos', 'review-apply', 'pace'):
            return review_commands.dispatch(args, session, _emit)
        if args.command == 'resolve-handoff':
            plan = resolve_handoff.review_handoff(session.current, session.sequences, args.destination,
                profile=args.profile, edition=args.edition, proxies=not args.no_proxies, photos=args.photos,
                formats=() if args.no_interchange else args.format or resolve_handoff.FORMATS, revision=session.revision,
                project_path=path, full_verification=args.full_verification)
            if args.token is None:
                _emit(plan.summary(), args.json)
                return 0
            if args.token != plan.token:
                raise ValueError('The handoff changed. Review sources, settings and destination again.')
            runner = FFmpegRunner()
            previous = signal.signal(signal.SIGINT, lambda *_: runner.cancel())
            try:
                result = resolve_handoff.publish_handoff(plan, runner, log=lambda text: print(text, file=sys.stderr))
            finally:
                signal.signal(signal.SIGINT, previous)
            _emit({'success': result.success, 'cancelled': result.cancelled, 'message': result.message,
                   'completed': list(map(str, result.completed))}, args.json)
            return 130 if result.cancelled else 0 if result.success else 1
        if args.command == "package":
            from .package import explicit_proxy_roots, publish_package, review_package
            roots = explicit_proxy_roots(args.proxy_root)
            plan = review_package(session.current, session.sequences, args.destination, portable=not args.consolidate,
                                  proxy_roots=roots, quality=args.quality)
            if args.token is None:
                _emit(plan.summary(), args.json)
            else:
                if args.token != plan.token:
                    raise ValueError("The package plan changed. Review sources and destination again.")
                target = publish_package(plan)
                _emit({"message": "Project copy verified.", "completed": [str(target)]}, args.json)
            return 0
        if args.command.startswith("template-"):
            result = template_action(session, args.command.removeprefix('template-'), args.name, args.directory,
                                     delivery_only=getattr(args, 'delivery_only', False), token=getattr(args, 'token', None))
            if args.command == "template-apply":
                if args.save_as.expanduser().resolve() == path:
                    raise ValueError("Choose a new project file for the template.")
                session.save(args.save_as)
                result['path'] = str(session.file.path)
            _emit(result, args.json)
            return 0
        if args.command == "review-sources":
            _emit(review_sources(session.current), args.json)
            return 0
        if args.command == "relink-review":
            report = review_relink(session.current, str(Path(args.old).expanduser().absolute()),
                                   str(Path(args.candidate).expanduser().absolute()))
            _emit(report, args.json)
            return 0
        if args.command in {"relink", "extend-sources"}:
            review = json.loads(args.review.expanduser().read_text(encoding="utf-8"))
            if args.command == "relink":
                choices = json.loads(args.choices.expanduser().read_text(encoding="utf-8"))
                project = apply_relink(session.current, review, choices)
            else:
                project = extend_sources(session.current, review, args.clip)
            known = set(project.known_refs())
            sequences = [seq for seq in scan_project(project) if SequenceRef.of(seq) in known]
            session.commit(project)
            session.set_catalog(sequences)
            session.save(allow_upgrade=args.allow_upgrade)
        if args.command == "edit":
            raw = sys.stdin.read() if args.patch == "-" else Path(args.patch).expanduser().read_text(encoding="utf-8")
            _edit(session, json.loads(raw))
            session.save(allow_upgrade=args.allow_upgrade)
        if args.command == "crop-preset-save":
            saved = save_clip_crop_preset(session, args.clip, args.name, args.preset_dir, overwrite=args.overwrite)
            _emit({"path": str(saved), "message": "Independent crop preset saved."}, args.json)
            return 0
        if args.command == "crop-preset-apply":
            apply_crop_preset(session, args.clip, args.name, args.preset_dir)
            session.save(allow_upgrade=args.allow_upgrade)
        if args.command == "delivery-preset-save":
            saved = save_delivery_preset(session, args.name, args.preset_dir, overwrite=args.overwrite)
            _emit({"path": str(saved), "message": "Independent delivery preset saved."}, args.json)
            return 0
        if args.command == "delivery-preset-apply":
            apply_delivery_preset(session, args.name, args.preset_dir)
            session.save(allow_upgrade=args.allow_upgrade)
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
            review = _review_png(destination, path, args.overwrite)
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
                if _preview_replaces_source(session.current, session.sequences, destination):
                    raise ValueError("A preview cannot replace a source frame.")
                atomic_write_bytes(destination, image, overwrite=review.check(0))
            except Exception:
                if runner._cancelled.is_set():
                    raise KeyboardInterrupt from None
                raise
            finally:
                signal.signal(signal.SIGINT, previous)
            _emit({**metadata, "destination": str(destination)}, args.json)
            return 0
        if args.command == "export-photos":
            return photo_export.dispatch(args, session, path, _emit)
        if args.command not in {"render", "validate"}:
            if session.file and session.file.warning and args.command not in {"inspect", "scan"}:
                print(session.file.warning, file=sys.stderr)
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
            review = review_outputs(session.current, session.sequences, output, args.name_template, project_path=path)
            result = render_project(session.current, session.sequences, output, runner, cache.expanduser().resolve(),
                                    overwrite=args.overwrite, validate_only=args.command == "validate", review=review,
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

