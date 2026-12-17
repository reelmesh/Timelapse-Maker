"""Local automation sessions using the same editing and export operations as GTK."""
from dataclasses import replace
from pathlib import Path
import threading

from .access import FileScope
from .presets import (EXPORT_BUILTINS, export_values, list_export_presets, apply_delivery_preset,
                      save_delivery_preset, remove_export_preset, restore_export_preset)
from .crop_presets import (CROP_BUILTINS, apply_crop_preset, list_crop_presets,
                           remove_crop_preset, restore_crop_preset, save_clip_crop_preset)
from .engine import CODECS, delivery_profiles
from .jobs import JobManager
from .native import native_executable
from .metadata import inspect_frame
from .operations import ProjectSession, apply_edit, import_folder, scan_project, preview_target, timeline_inspect, lens_catalog, with_lens_selection
from .project import PROJECT_VERSION, SequenceRef, serialized_project_text
from .preferences import read_preferences, update_preferences
from .preview import validate_region
from .relink import apply_relink, capture_sources, review_relink
from .rendering import planned_outputs
from .naming import resolve_template


MAX_SESSIONS = 8
MAX_PROJECT_BYTES = 8 * 1024**2
MAX_CLIPS = 10000
TOOLS = (
    "gui_inspect", "gui_edit", "gui_history", "gui_viewer", "gui_capture",
    "gui_file", "gui_playback", "gui_export", "gui_operation",
    "preferences_get", "preferences_set",
    "capabilities", "project_create", "project_open", "project_inspect", "project_scan",
    "project_edit", "project_save", "project_history", "project_relink_review", "project_relink", "project_close",
    "render_start", "render_validate", "timeline_inspect", "lens_catalog", "frame_inspect", "frame_preview", "job_status", "job_cancel",
    "delivery_preset_list", "delivery_preset_save", "delivery_preset_apply", "delivery_preset_remove", "delivery_preset_restore",
    "crop_preset_list", "crop_preset_save", "crop_preset_apply", "crop_preset_remove", "crop_preset_restore",
)


class AutomationService:
    def __init__(self, read_roots, write_roots, cache_root, *, gui_socket=None):
        self.scope = FileScope(read_roots, write_roots)
        self.gui_socket = gui_socket
        self.cache_root = self.scope.write(cache_root)
        self.jobs = JobManager(self.cache_root)
        self.sessions = {}
        self._lock = threading.RLock()
        self._closed = False

    def call(self, name, arguments):
        if name not in TOOLS:
            raise ValueError(f"Unknown automation operation: {name}")
        if not isinstance(arguments, dict):
            raise ValueError("Tool arguments must be an object.")
        # Job cancellation/status must remain available while another request scans media.
        if name in {"job_status", "job_cancel"}:
            return getattr(self, name)(**arguments)
        with self._lock:
            if self._closed:
                raise RuntimeError("Automation server is closed.")
            return getattr(self, name)(**arguments)

    def _session(self, session_id, expected_revision=...):
        if not isinstance(session_id, str) or session_id not in self.sessions:
            raise ValueError("Unknown project session. Open or create a project first.")
        session = self.sessions[session_id]
        if expected_revision is not ...:
            if type(expected_revision) is not int or expected_revision < 0:
                raise ValueError("Expected revision must be a non-negative integer.")
            session._check_revision(expected_revision)
        return session

    def _capacity(self):
        if len(self.sessions) >= MAX_SESSIONS:
            raise ValueError("Eight projects are already open. Close a session before opening another.")

    def _catalog(self, session, sequences):
        self._clip_limit(session.current, sequences)
        self.scope.sequences(sequences)
        session.commit(capture_sources(session.current, sequences, check_path=self.scope.read))
        session.set_catalog(sequences)

    @staticmethod
    def _clip_limit(project, sequences=()):
        refs = {*project.known_refs(), *(SequenceRef.of(seq) for seq in sequences)}
        if len(refs) > MAX_CLIPS:
            raise ValueError(f"Automation supports at most {MAX_CLIPS} clips per project.")

    @staticmethod
    def _inspect(session):
        return {**session.inspect(), "path": str(session.file.path) if session.file else None}

    def capabilities(self):
        return {"tools": list(TOOLS), "transport": "stdio", "gui_attached": False,
                "bridge_configured": self.gui_socket is not None,
                "native_renderer": native_executable() is not None,
                "codecs": list(CODECS), "delivery_profiles": delivery_profiles(), "session_limit": MAX_SESSIONS,
                "history_limit": 100, "active_media_jobs": 1,
                "clip_ids": "persisted-project", "preview": "source/output PNG; bounded source-pixel regions",
                "timeline": "mode-aware checked-clip spans and global output ticks; timeline_inspect and frame_preview timeline:true",
                "project_schema": PROJECT_VERSION, "relink": "review-then-apply",
                "delivery_presets": "built-ins and independent saved delivery snapshots; revision-checked apply with undo",
                "crop_presets": "independent source-pixel snapshots with optional ratio lock",
                "framing_transfer": "exclusive project_edit/gui_edit patch framing_transfer: source clip selector, targets array and tools array (crop, pan_zoom, straighten, warp, lens); checked online targets, matching geometry, one undo step",
                "cuts": "per-clip timing trim_cuts [start,end) and trim_splits in source frames; exclusive timing actions split, remove_piece, restore_cut (frame), clear_cuts:true, ripple {boundary,side,delta} or roll {boundary,delta} at edit points 0 (In)..n (Out), slip/slide {piece,delta} of pieces 0..n-1",
                "markers": "per-clip zero-based source-frame markers; exclusive project_edit markers action add/remove/set [frames] or clear:true with clip; not a render setting",
                "pan_zoom": "per-clip source-pixel Start/End boxes; project_edit pan_zoom fields or exclusive swap:true; linear/ease_in_out motion",
                "straighten": "per-clip Level: horizon guide or opposing perspective guides with auto fill; project_edit straighten fields; bypass retains guides",
                "transform": "per-clip position, zoom x/y, rotation, flips and zoom to fill; project_edit transform fields, or piece P values/reset overrides; projects before schema 20 move Level's manual angle and flips here",
                "warp": "per-clip smooth pinned-edge mesh; project_edit warp fields; normalized anchors retained across grid changes; source-aware fold validation",
                "lens": "per-clip selected calibration snapshot plus independent manual radial correction; frame_inspect discovers compatible profiles; lens_catalog plus frame_inspect lens_selection creates explicit portable overrides with centered sensor-crop geometry; folder import applies an unambiguous detected profile when the lens-auto-apply preference is on (interpolated between calibrated focal lengths; skipped when camera, lens or focal changes within a clip); vignetting, colour-fringing, strength and auto-scale fields",
                "read_roots": list(map(str, self.scope.read_roots)),
                "write_roots": list(map(str, self.scope.write_roots))}

    def _gui(self, action, arguments):
        from .gui_bridge import gui_request
        if self.gui_socket is None:
            raise RuntimeError("No GUI bridge configured. Start an opted-in GUI and pass --gui-socket.")
        return gui_request(self.gui_socket, action, arguments, self.scope)

    def gui_inspect(self):
        return self._gui("inspect", {})

    def gui_edit(self, session_id, expected_revision, patch):
        return self._gui("edit", {"session_id": session_id, "expected_revision": expected_revision, "patch": patch})

    def gui_history(self, session_id, expected_revision, action):
        return self._gui("history", {"session_id": session_id, "expected_revision": expected_revision, "action": action})

    def gui_viewer(self, session_id, expected_revision, expected_view_revision, patch):
        return self._gui("viewer", {"session_id": session_id, "expected_revision": expected_revision,
                                    "expected_view_revision": expected_view_revision, "patch": patch})

    def gui_capture(self, session_id, expected_revision, expected_view_revision, view):
        return self._gui("capture", {"session_id": session_id, "expected_revision": expected_revision,
                                     "expected_view_revision": expected_view_revision, "view": view})

    def gui_file(self, session_id, expected_revision, action, path=None, overwrite=False,
                 discard=False, review=None, choices=None):
        return self._gui("file", {"session_id": session_id, "expected_revision": expected_revision,
                                 "action": action, "path": path, "overwrite": overwrite, "discard": discard,
                                 "review": review, "choices": choices})

    def gui_playback(self, session_id, expected_revision, action):
        return self._gui("playback", {"session_id": session_id, "expected_revision": expected_revision, "action": action})

    def gui_export(self, session_id, expected_revision, action, overwrite=False):
        return self._gui("export", {"session_id": session_id, "expected_revision": expected_revision,
                                   "action": action, "overwrite": overwrite})

    def gui_operation(self, operation_id):
        return self._gui("operation", {"operation_id": operation_id})

    def _preference_paths(self, values):
        for key, check in (("last-input-folder", self.scope.read), ("last-output-folder", self.scope.write)):
            if values.get(key):
                try:
                    check(values[key])
                except (ValueError, PermissionError) as error:
                    raise PermissionError("Remembered preference folder is outside the configured scope.") from error

    def preferences_get(self):
        result = read_preferences()
        self._preference_paths(result["values"])
        return result

    def preferences_set(self, patch, expected_revision):
        if not isinstance(expected_revision, str):
            raise ValueError("Preference revision must be a string.")
        if not isinstance(patch, dict):
            raise ValueError("Preferences patch must be an object.")
        self.preferences_get()
        self._preference_paths(patch)
        result = update_preferences(patch, expected_revision=expected_revision)
        self._preference_paths(result["values"])
        return result

    def project_create(self, input_folder=None, output_folder=""):
        self._capacity()
        session = ProjectSession()
        project = session.current
        if output_folder:
            project = replace(project, output_folder=str(self.scope.write(output_folder)))
        if input_folder is not None:
            root = self.scope.read(input_folder)
            self.scope.scan(replace(project, input_folder=str(root)))
            project, sequences = import_folder(project, root)
        session.commit(project)
        if input_folder is not None:
            self._catalog(session, sequences)
        self.sessions[session.session_id] = session
        return self._inspect(session)

    def project_open(self, path):
        self._capacity()
        path = self.scope.read(path)
        if not path.is_file() or path.stat().st_size > MAX_PROJECT_BYTES:
            raise ValueError("Choose a regular project file no larger than 8 MiB.")
        session = ProjectSession.open(path)
        self._clip_limit(session.current)
        self.scope.scan(session.current)
        self._catalog(session, scan_project(session.current))
        self.sessions[session.session_id] = session
        return self._inspect(session)

    def project_inspect(self, session_id):
        return self._inspect(self._session(session_id))

    def project_scan(self, session_id, expected_revision, input_folder=None):
        session = self._session(session_id, expected_revision)
        if input_folder is None:
            project = session.current
            self.scope.scan(project)
            sequences = scan_project(project)
        else:
            root = self.scope.read(input_folder)
            candidate = replace(session.current, input_folder=str(root))
            self.scope.scan(candidate)
            project, sequences = import_folder(session.current, root)
        candidate = ProjectSession(project)
        self._catalog(candidate, sequences)
        session.commit(candidate.current, expected_revision=expected_revision)
        session.set_catalog(candidate.sequences)
        return self._inspect(session)

    def project_edit(self, session_id, expected_revision, patch):
        session = self._session(session_id, expected_revision)
        if not isinstance(patch, dict):
            raise ValueError("Edit patch must be an object.")
        if "output_folder" in patch and patch["output_folder"] != "":
            self.scope.write(patch["output_folder"])
        self.scope.project(session.current)
        if "framing_transfer" in patch:
            self.scope.sequences(session.sequences)
        apply_edit(session, patch, expected_revision=expected_revision)
        return self._inspect(session)

    def project_save(self, session_id, expected_revision, path=None, overwrite=False):
        session = self._session(session_id, expected_revision)
        target = path if path is not None else session.file.path if session.file else None
        target = self.scope.write(target)
        self.scope.project(session.current)
        if len(serialized_project_text(session.current).encode("utf-8")) > MAX_PROJECT_BYTES:
            raise ValueError("Project exceeds the automation 8 MiB project limit; reduce its catalog before saving.")
        session.save(target, overwrite=overwrite, expected_revision=expected_revision)
        return self._inspect(session)

    def project_history(self, session_id, expected_revision, action):
        session = self._session(session_id, expected_revision)
        if action not in {"undo", "redo"}:
            raise ValueError("History action must be undo or redo.")
        getattr(session, action)(expected_revision=expected_revision)
        return self._inspect(session)

    def project_relink_review(self, session_id, expected_revision, old_path, new_path):
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        report = review_relink(session.current, old_path, new_path, check_path=self.scope.read)
        return {"revision": session.revision, "review": report}

    def project_relink(self, session_id, expected_revision, review, choices):
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        project = apply_relink(session.current, review, choices, check_path=self.scope.read)
        # Validate availability before publishing the replacement as one undo step.
        self.scope.scan(project)
        known = set(project.known_refs())
        sequences = [seq for seq in scan_project(project) if SequenceRef.of(seq) in known]
        self.scope.sequences(sequences)
        candidate = ProjectSession(project)
        candidate.set_catalog(sequences)
        session.commit(candidate.current, expected_revision=expected_revision)
        session.set_catalog(sequences)
        return self._inspect(session)

    def project_close(self, session_id):
        self._session(session_id)
        del self.sessions[session_id]
        return {"closed": session_id}

    def crop_preset_list(self, directory=None):
        saved = list_crop_presets(directory, check_path=self.scope.read)
        return {"presets": [{"name": name, "ratio": ratio, "builtin": True}
                            for name, ratio in CROP_BUILTINS.items()] + saved}

    def crop_preset_save(self, session_id, expected_revision, clip_id, name, directory=None, overwrite=False):
        session = self._session(session_id, expected_revision)
        path = save_clip_crop_preset(session, clip_id, name, directory,
            expected_revision=expected_revision, overwrite=overwrite,
            check_path=self.scope.write, check_source=self.scope.read)
        return {"name": name, "path": str(path), "revision": session.revision}

    def crop_preset_apply(self, session_id, expected_revision, clip_id, name, directory=None):
        session = self._session(session_id, expected_revision)
        apply_crop_preset(session, clip_id, name, directory,
                          expected_revision=expected_revision, check_path=self.scope.read)
        return self._inspect(session)

    def crop_preset_remove(self, name, directory=None):
        contents = remove_crop_preset(name, directory, check_path=self.scope.write)
        return {"name": name, "contents": contents}

    def crop_preset_restore(self, name, contents, directory=None):
        path = restore_crop_preset(name, contents, directory, check_path=self.scope.write)
        return {"name": name, "path": str(path)}

    def delivery_preset_list(self, directory=None):
        saved = list_export_presets(directory, check_path=self.scope.read)
        return {"presets": [{"name": name, "settings": export_values(settings), "builtin": True}
                            for name, settings in EXPORT_BUILTINS.items()] + saved}

    def delivery_preset_save(self, session_id, expected_revision, name, directory=None, overwrite=False):
        session = self._session(session_id, expected_revision)
        path = save_delivery_preset(session, name, directory, expected_revision=expected_revision,
                                    overwrite=overwrite, check_path=self.scope.write)
        return {"name": name, "path": str(path), "revision": session.revision}

    def delivery_preset_apply(self, session_id, expected_revision, name, directory=None):
        session = self._session(session_id, expected_revision)
        apply_delivery_preset(session, name, directory, expected_revision=expected_revision,
                              check_path=self.scope.read)
        return self._inspect(session)

    def delivery_preset_remove(self, name, directory=None):
        contents = remove_export_preset(name, directory, check_path=self.scope.write)
        return {"name": name, "contents": contents}

    def delivery_preset_restore(self, name, contents, directory=None):
        path = restore_export_preset(name, contents, directory, check_path=self.scope.write)
        return {"name": name, "path": str(path)}

    def render_start(self, session_id, expected_revision, output_folder=None, overwrite=False, name_template=None):
        return self._render_request(session_id, expected_revision, output_folder, overwrite, False, name_template)

    def render_validate(self, session_id, expected_revision, output_folder=None, overwrite=False, name_template=None):
        return self._render_request(session_id, expected_revision, output_folder, overwrite, True, name_template)

    def _render_request(self, session_id, expected_revision, output_folder, overwrite, validate_only, name_template=None):
        session = self._session(session_id, expected_revision)
        project = session.current
        directory = self.scope.write(output_folder if output_folder is not None else project.output_folder)
        self.scope.project(project)
        self.scope.sequences(session.sequences)
        # Resolve once so the scope check and the job write the same names even if the preference changes.
        name_template = resolve_template(name_template)
        for destination in planned_outputs(project, session.sequences, directory, name_template):
            self.scope.write(destination)
        self.scope.write(self.cache_root)
        return self.jobs.start_render(project, session.sequences, directory, overwrite=overwrite, validate_only=validate_only,
                                      name_template=name_template)

    def timeline_inspect(self, session_id, expected_revision, clip_id=None, output_frame=None):
        session = self._session(session_id, expected_revision)
        return {"revision": session.revision,
                **timeline_inspect(session.current, session.sequences,
                                   clip_id=clip_id, output_frame=output_frame)}

    def lens_catalog(self, camera=None):
        return lens_catalog(camera)

    def frame_inspect(self, session_id, expected_revision, clip_id, source_index=0, lens_selection=None):
        session = self._session(session_id, expected_revision)
        metadata = inspect_frame(session.current, session.sequences, clip_id, source_index,
                                 check_path=self.scope.read)
        return {"revision": session.revision, **with_lens_selection(metadata, lens_selection)}

    def frame_preview(self, session_id, expected_revision, clip_id=None, output_frame=0, view="output", region=None, timeline=False):
        session = self._session(session_id, expected_revision)
        if region is not None:
            region = validate_region(region)
            if view != "source":
                raise ValueError("Full-resolution region inspection requires the source view.")
        sequence, output_frame, position = preview_target(
            session, clip_id=clip_id, output_frame=output_frame, timeline=timeline)
        self.scope.project(session.current)
        self.scope.sequences((sequence,))
        self.scope.write(self.cache_root)
        return self.jobs.start_preview(session.current, sequence, output_frame=output_frame, view=view,
                                       **({"region": region} if region is not None else {}),
                                       **({"timeline_position": position} if position is not None else {}))

    def job_status(self, job_id):
        return self.jobs.status(job_id)

    def job_cancel(self, job_id):
        return self.jobs.cancel(job_id)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self.sessions.clear()
        self.jobs.close()
