"""Local automation sessions using the same editing and export operations as GTK."""
from dataclasses import replace
import hashlib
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
from .operations import (ProjectSession, add_folder, apply_edit, import_folder, scan_project, project_version,
                         preview_target, timeline_inspect, lens_catalog, with_lens_selection)
from .project import PROJECT_VERSION, SequenceRef, serialized_project_text
from .project_library import list_templates, template_action
from .source_changes import extend_sources, review_sources
from .preferences import read_preferences, update_preferences
from .preview import validate_region
from .relink import apply_relink, capture_sources, review_relink
from .rendering import review_outputs


MAX_SESSIONS = 8
MAX_PROJECT_BYTES = 8 * 1024**2
MAX_CLIPS = 10000
TOOLS = (
    "gui_inspect", "gui_edit", "gui_history", "gui_viewer", "gui_capture",
    "gui_file", "gui_playback", "gui_export", "gui_operation",
    "preferences_get", "preferences_set",
    "capabilities", "project_create", "project_open", "project_inspect", "project_scan",
    "project_edit", "project_save", "project_history", "project_relink_review", "project_relink", "project_close",
    "project_sources_review", "project_extend_sources", "project_version", "project_template", "template_list",
    "video_inspect", "project_package", "photo_export", "video_convert", "resolve_handoff",
    "queue_list", "queue_add", "queue_duplicate", "queue_change", "queue_run",
    "review_start", "review_report", "review_apply", "project_pacing", "project_bridge",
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
        self._last_review = None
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

    def _catalog(self, session, project, sequences, expected_revision=None):
        self._clip_limit(project, sequences)
        self.scope.sequences(sequences)
        project = capture_sources(project, sequences, check_path=self.scope.read)
        session.set_catalog(sequences, project=project, expected_revision=expected_revision)

    @staticmethod
    def _clip_limit(project, sequences=()):
        refs = {*project.known_refs(), *(SequenceRef.of(seq) for seq in sequences)}
        if len(refs) > MAX_CLIPS:
            raise ValueError(f"Automation supports at most {MAX_CLIPS} clips per project.")

    @staticmethod
    def _inspect(session):
        result = {**session.inspect(), "path": str(session.file.path) if session.file else None}
        if session.file and session.file.warning:
            result["warning"] = session.file.warning
        return result

    def capabilities(self):
        return {"tools": list(TOOLS), "transport": "stdio", "gui_attached": False,
                "bridge_configured": self.gui_socket is not None,
                "native_renderer": native_executable() is not None,
                "codecs": list(CODECS), "delivery_profiles": delivery_profiles(), "session_limit": MAX_SESSIONS,
                "history_limit": 100, "active_media_jobs": 1,
                "clip_ids": "persisted-project", "preview": "source/output RGB48 PNG, region uses selected view, 2–1152 pixels per side, 8 MiB",
                "timeline": "mode-aware checked-clip spans and global output ticks; timeline_inspect and frame_preview timeline:true",
                "project_schema": PROJECT_VERSION, "relink": "review-then-apply",
                "duplicate_edit": "Exclusive project_edit/gui_edit patch duplicate_edit accepts one clip selector, shares originals and copies edits independently.",
                "add_folder": "project_scan with add:true or gui_file action add keeps current sources and edits.",
                "source_changes": "project_sources_review reports changes and timing impact. project_extend_sources accepts reviewed contiguous extensions only.",
                "delivery_presets": "built-ins and independent saved delivery snapshots; revision-checked apply with undo",
                "crop_presets": "independent source-pixel snapshots with optional ratio lock",
                "framing_transfer": "Exclusive project_edit/gui_edit patch with source, targets and tools (crop, pan_zoom, straighten, transform, warp, lens). Checked online targets and matching geometry are required. Transform keeps the target's piece overrides.",
                "tool_transfer": "Exclusive project_edit/gui_edit patch with source, targets and tools. Applies compatible Edit tool settings to online targets in one undo step.",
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
                 discard=False, review=None, choices=None, allow_upgrade=False):
        return self._gui("file", {"session_id": session_id, "expected_revision": expected_revision,
                                 "action": action, "path": path, "overwrite": overwrite, "discard": discard,
                                 "review": review, "choices": choices, "allow_upgrade": allow_upgrade})

    def gui_playback(self, session_id, expected_revision, action):
        return self._gui("playback", {"session_id": session_id, "expected_revision": expected_revision, "action": action})

    def gui_export(self, session_id, expected_revision, action, overwrite=False):
        return self._gui("export", {"session_id": session_id, "expected_revision": expected_revision,
                                   "action": action, "overwrite": overwrite})

    def gui_operation(self, operation_id):
        return self._gui("operation", {"operation_id": operation_id})

    def _preference_paths(self, values):
        from .cache_storage import parse_cache_roots
        for folder in parse_cache_roots(values.get("cache-roots", "")):
            try:
                self.scope.write(folder)
            except PermissionError as error:
                raise PermissionError("Cache folder is outside the configured write roots.") from error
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
            self._catalog(session, project, sequences)
        else:
            session.commit(project)
        self.sessions[session.session_id] = session
        return self._inspect(session)

    def project_open(self, path):
        self._capacity()
        path = self.scope.read(path)
        if not path.is_file() or path.stat().st_size > MAX_PROJECT_BYTES:
            raise ValueError("Choose a regular project file no larger than 8 MiB.")
        session = ProjectSession.open(path, check_read=self.scope.read)
        self._clip_limit(session.current)
        self.scope.scan(session.current)
        self._catalog(session, session.current, scan_project(session.current, check_path=self.scope.read))
        self.sessions[session.session_id] = session
        return self._inspect(session)

    def project_inspect(self, session_id):
        return self._inspect(self._session(session_id))

    def project_scan(self, session_id, expected_revision, input_folder=None, replace_existing=False, add=False):
        session = self._session(session_id, expected_revision)
        if type(replace_existing) is not bool:
            raise ValueError("replace_existing must be true or false.")
        if type(add) is not bool or add and (replace_existing or input_folder is None):
            raise ValueError("add must be a boolean and requires an input folder without replacement.")
        if input_folder is None:
            if replace_existing:
                raise ValueError("Choose an input_folder to replace the current sequences.")
            project = session.current
            self.scope.scan(project)
            sequences = scan_project(project, check_path=self.scope.read)
        else:
            root = self.scope.read(input_folder)
            candidate = replace(session.current, input_folder=str(root))
            self.scope.scan(candidate)
            if add:
                self.scope.scan(session.current)
                project, sequences = add_folder(session.current, root, check_path=self.scope.read)
            else:
                project, sequences = import_folder(session.current, root, replace_existing=replace_existing,
                                                   check_path=self.scope.read)
        self._catalog(session, project, sequences, expected_revision)
        return self._inspect(session)

    def project_edit(self, session_id, expected_revision, patch):
        session = self._session(session_id, expected_revision)
        if not isinstance(patch, dict):
            raise ValueError("Edit patch must be an object.")
        if "output_folder" in patch and patch["output_folder"] != "":
            self.scope.write(patch["output_folder"])
        self.scope.project(session.current)
        if "variant" in patch:
            candidate = ProjectSession(session.current)
            apply_edit(candidate, patch)
            self.scope.project(candidate.current)
            session.commit(candidate.current, expected_revision=expected_revision)
            return self._inspect(session)
        if {"framing_transfer", "tool_transfer"} & patch.keys():
            self.scope.sequences(session.sequences)
        apply_edit(session, patch, expected_revision=expected_revision)
        return self._inspect(session)

    def project_save(self, session_id, expected_revision, path=None, overwrite=False, allow_upgrade=False):
        session = self._session(session_id, expected_revision)
        target = path if path is not None else session.file.path if session.file else None
        resolved = self.scope.write(target)
        if session.file and Path(target).expanduser().absolute() == session.file.path and resolved != session.file.path:
            raise ValueError('The project folder changed. Reopen or save to a new file.')
        self.scope.project(session.current)
        if len(serialized_project_text(session.current).encode("utf-8")) > MAX_PROJECT_BYTES:
            raise ValueError("Project exceeds the automation 8 MiB project limit; reduce its catalog before saving.")
        session.save(resolved, overwrite=overwrite, expected_revision=expected_revision,
                     allow_upgrade=allow_upgrade, check_write=self.scope.write)
        return self._inspect(session)

    def project_history(self, session_id, expected_revision, action):
        session = self._session(session_id, expected_revision)
        target = session.history_target(action)
        self.scope.project(target)
        self._clip_limit(target)
        sequences = None
        if target.input_folder != session.current.input_folder or target.clips != session.current.clips:
            # Match the GUI's history restore. Only load clips present at that point in
            # history, so a rescan cannot reintroduce a discovery that was just undone.
            self.scope.scan(target)
            known = set(target.known_refs())
            sequences = [seq for seq in scan_project(target, check_path=self.scope.read) if SequenceRef.of(seq) in known]
            self.scope.sequences(sequences)
            ProjectSession(target).set_catalog(sequences)
        getattr(session, action)(expected_revision=expected_revision)
        if sequences is not None:
            session.set_catalog(sequences)
        return self._inspect(session)

    def project_version(self, session_id, expected_revision, action, name=None, version_id=None,
                        clip_id=None, parameters=None, save_as=None):
        session = self._session(session_id, expected_revision)
        return project_version(session, action, name=name, version_id=version_id, clip_id=clip_id,
                               parameters=parameters, expected_revision=expected_revision, scope=self.scope,
                               save_as=save_as)

    def template_list(self, directory):
        self.scope.read(directory)
        return {"templates": list_templates(directory, check_path=self.scope.read)}

    def project_template(self, session_id, expected_revision, action, name, directory, delivery_only=False, token=None):
        session = self._session(session_id, expected_revision)
        (self.scope.write if action == 'save' else self.scope.read)(directory)
        return template_action(session, action, name, directory, delivery_only=delivery_only, token=token,
                               scope=self.scope, expected_revision=expected_revision)

    def project_relink_review(self, session_id, expected_revision, old_path, new_path):
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        report = review_relink(session.current, old_path, new_path, check_path=self.scope.read)
        return {"revision": session.revision, "review": report}

    def video_inspect(self, path):
        from .video_inspect import inspect_video
        self.jobs.check_available()
        resolved = self.scope.read(path)
        if Path(path).expanduser().is_symlink() or not resolved.is_file():
            raise ValueError("Choose a local regular video file without a symbolic link.")
        return inspect_video(resolved)

    def _new_destination(self, destination):
        resolved = self.scope.write(destination)
        requested = Path(destination).expanduser()
        if requested != resolved or requested.is_symlink():
            raise ValueError('Choose an absolute destination without links or parent references.')
        self.scope.write(resolved.parent)
        return resolved

    def _queue(self, directory):
        from .persistent_queue import QueueStore
        folder = self.scope.write(directory)
        if folder != Path(directory).expanduser():
            raise ValueError('Choose an absolute queue folder without links or parent references.')
        return QueueStore(folder, scope=self.scope)

    def queue_list(self, directory):
        return self._queue(directory).inspect()

    def queue_add(self, session_id, expected_revision, directory, variant_ids=None, output_folder=None,
                  full_verification=False, name_template=None, token=None, overwrite=False, queue_revision=None):
        session = self._session(session_id, expected_revision)
        store = self._queue(directory)
        batch = store.review_session(session, variant_ids=variant_ids, output_folder=output_folder,
                                     full_verification=full_verification, name_template=name_template)
        return store.submit(batch, token=token, overwrite=overwrite, expected_revision=queue_revision)

    def queue_duplicate(self, directory, identifier, destination, token=None, overwrite=False, expected_revision=None):
        store = self._queue(directory)
        self.scope.write(destination)
        batch = store.duplicate_review(identifier, destination)
        return store.submit(batch, token=token, overwrite=overwrite, expected_revision=expected_revision)

    def queue_change(self, directory, identifier, action, index=None, expected_revision=None):
        return self._queue(directory).change(action, identifier, index=index, expected_revision=expected_revision)

    def queue_run(self, directory, identifier=None, expected_revision=None):
        self.jobs.check_available()
        store = self._queue(directory)
        state = store.inspect()
        store._expect(state, expected_revision)
        return self.jobs.start_queue(store, identifier=identifier, expected_revision=state['revision'])

    def review_start(self, session_id, expected_revision, clip_id, workflow='artwork', rules=None, reference=None,
                     policy=None, automatic_rules=None, exclude_duplicates=None):
        from .frame_review import analyze
        session = self._session(session_id, expected_revision)
        self.jobs.check_available()
        project, catalog = session.current, session.sequences
        self.scope.project(project)
        self.scope.sequences(catalog)
        session.resolve_clip(clip_id)
        cache = self.scope.write(self.cache_root / 'analyses')
        def task(runner, progress):
            result = analyze(project, catalog, clip_id, runner=runner, root=cache, workflow=workflow, rules=rules,
                             reference=reference, policy=policy, automatic_rules=automatic_rules,
                             exclude_duplicates=exclude_duplicates, check_path=self.scope.read,
                             progress=lambda phase, i, count: progress(phase, 1, 1, clip_id, i, count))
            with self._lock:
                self._session(session_id, expected_revision)
                if runner._cancelled.is_set():
                    raise ValueError('Photo review cancelled.')
                self._last_review = session_id, expected_revision, replace(result, samples=())
            return dict(success=True, cancelled=False, message='Photo review ready.', **result.summary(limit=100))
        return self.jobs.start_review(task)

    def _review(self, session_id, expected_revision, token):
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        entry = self._last_review
        if not entry or entry[:2] != (session_id, expected_revision) or entry[2].token != token:
            raise ValueError('This photo review is unavailable or stale. Start another review.')
        return session, entry[2]

    def review_report(self, session_id, expected_revision, token, offset=0, limit=100):
        session, review = self._review(session_id, expected_revision, token)
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError('Request between one and 500 findings.')
        review.verify(session.current, session.sequences, check_path=self.scope.read)
        return review.summary(offset=offset, limit=limit)

    def review_apply(self, session_id, expected_revision, token, choices=(), features=(), automatic=False):
        from .frame_review import candidate
        session, review = self._review(session_id, expected_revision, token)
        updated = candidate(session.current, session.sequences, review, choices, features=features,
                            automatic=automatic, check_path=self.scope.read)
        self.scope.project(updated)
        session.commit(updated, expected_revision=expected_revision)
        return self._inspect(session)

    def project_pacing(self, session_id, expected_revision, clip_id, mode='manual', changes=None, target_seconds=None,
                       keep=None, frame=None, method=None, effects=None, review_token=None, token=None):
        from .operations import pacing_plan
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        if review_token is not None:
            if changes is not None or mode not in ('interval', 'progress', 'adaptive'):
                raise ValueError('Choose one measurement source for interval, progress or adaptive pacing.')
            _, evidence = self._review(session_id, expected_revision, review_token)
            if evidence.clip_id != clip_id:
                raise ValueError('Select the reviewed clip for this timing operation.')
            evidence.verify(session.current, session.sequences, check_path=self.scope.read)
            changes = evidence.timestamps if mode == 'interval' else evidence.changes
        result = pacing_plan(session, clip_id, expected_revision=expected_revision, check_path=self.scope.read,
                             token=token, mode=mode, changes=changes if changes is not None else (),
                             target_seconds=target_seconds, keep=keep, frame=frame, method=method, effects=effects)
        return self._inspect(session) if result is None else result

    def project_bridge(self, session_id, expected_revision, left_id, right_id, destination, method, token=None):
        from contextlib import contextmanager
        from .gap_bridge import review_bridge
        session = self._session(session_id, expected_revision)
        self.jobs.check_available()
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        plan = review_bridge(session.current, session.sequences, left_id, right_id, self._new_destination(destination),
                             method=method, check_read=self.scope.read, check_write=self.scope.write)
        if token is None:
            return plan.summary()
        if token != plan.token:
            raise ValueError('The take review changed. Review sources and destination again.')

        @contextmanager
        def publication(project, sequences):
            # Keep cancellation and status available during the copy. Hold the session only at publication.
            with self._lock:
                self._session(session_id, expected_revision)
                self._clip_limit(project, sequences)
                self.scope.project(project)
                self.scope.sequences(sequences)
                if len(serialized_project_text(project).encode()) > MAX_PROJECT_BYTES:
                    raise ValueError('The joined project would exceed the automation 8 MiB project limit.')
                yield
                session.set_catalog(sequences, project=project, expected_revision=expected_revision)

        return self.jobs.start_bridge(plan, check_read=self.scope.read, check_write=self.scope.write,
                                      publication=publication)

    def project_package(self, session_id, expected_revision, destination, portable=True, proxy_root=None,
                        quality='medium', token=None):
        from .package import explicit_proxy_roots, review_package
        session = self._session(session_id, expected_revision)
        self.jobs.check_available()
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        roots = explicit_proxy_roots(proxy_root, check_read=self.scope.read)
        plan = review_package(session.current, session.sequences, self._new_destination(destination),
                              portable=portable, proxy_roots=roots, quality=quality,
                              check_read=self.scope.read, check_write=self.scope.write)
        if len(plan.document.encode()) > MAX_PROJECT_BYTES:
            raise ValueError('The copied project would exceed the automation 8 MiB project limit.')
        if token is None:
            return plan.summary()
        if token != plan.token:
            raise ValueError('Package review changed. Review sources and destination again.')
        return self.jobs.start_package(plan, check_read=self.scope.read, check_write=self.scope.write)

    def resolve_handoff(self, session_id, expected_revision, destination, profile='prores', edition='free',
                        proxies=True, photos=False, formats=('edl', 'fcpxml', 'otio'), full_verification=False, token=None):
        from .resolve_handoff import review_handoff
        session = self._session(session_id, expected_revision)
        self.jobs.check_available()
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        plan = review_handoff(session.current, session.sequences, self._new_destination(destination),
            profile=profile, edition=edition, proxies=proxies, photos=photos, formats=formats, revision=expected_revision,
            project_path=session.file.path if session.file else None, full_verification=full_verification,
            check_read=self.scope.read, check_write=self.scope.write)
        if token is None:
            return plan.summary()
        if token != plan.token:
            raise ValueError('The handoff changed. Review sources, settings and destination again.')
        return self.jobs.start_handoff(plan, check_read=self.scope.read, check_write=self.scope.write)

    def photo_export(self, session_id, expected_revision, destination, mode=None, format=None,
                     validate_only=False, token=None):
        from .photo_export import review_photo_output
        from .relink import _stamp
        session = self._session(session_id, expected_revision)
        self.jobs.check_available()
        self.scope.project(session.current)
        self.scope.sequences(session.sequences)
        review = review_photo_output(session.current, session.sequences, self._new_destination(destination),
                                     mode=mode, format=format, project_path=session.file.path if session.file else None)
        digest = hashlib.sha256(repr((session_id, expected_revision, review)).encode())
        for clip in review.clips:
            for path in clip.sequence.frames:
                digest.update(repr(_stamp(path, self.scope.read)).encode())
        return self._submit_review(review, token, digest.hexdigest(), lambda: self.jobs.start_photos(
            session.current, session.sequences, review, validate_only=validate_only))

    def video_convert(self, input_path, destination, mode='frames', start='0', end='', interval='', indexes=(),
                      output_fps='24', format='png', codec_id='ffv1_mkv', omit_other_streams=False,
                      scale='original', validate_only=False, token=None):
        from .video_convert import review_conversion
        self.jobs.check_available()
        source = self.scope.read(input_path)
        if source != Path(input_path).expanduser() or not source.is_file():
            raise ValueError('Choose a local regular video file without symbolic links.')
        review = review_conversion(source, self._new_destination(destination), mode=mode, start=start,
                                   end=end, interval=interval, indexes=indexes, output_fps=output_fps,
                                   format=format, codec_id=codec_id, omit_other_streams=omit_other_streams,
                                   scale=scale)
        digest = hashlib.sha256(repr(review).encode()).hexdigest()
        return self._submit_review(review, token, digest, lambda: self.jobs.start_conversion(
            review, validate_only=validate_only))

    def _submit_review(self, review, token, expected, start):
        for path in review.paths:
            self.scope.write(path)
            self.scope.write(path.parent)
        self.scope.write(self.cache_root)
        if token is None:
            return {'review': review.summary(), 'token': expected, 'planned': list(map(str, review.paths))}
        if token != expected:
            raise ValueError('The source, settings or destination changed. Review the conversion again.')
        return start()

    def project_sources_review(self, session_id, expected_revision):
        session = self._session(session_id, expected_revision)
        self.scope.scan(session.current)
        return {"revision": session.revision, "review": review_sources(session.current, check_path=self.scope.read)}

    def project_extend_sources(self, session_id, expected_revision, review, clip_ids):
        session = self._session(session_id, expected_revision)
        self.scope.scan(session.current)
        project = extend_sources(session.current, review, clip_ids, check_path=self.scope.read)
        return self._publish_verified(session, project, expected_revision)

    def project_relink(self, session_id, expected_revision, review, choices):
        session = self._session(session_id, expected_revision)
        self.scope.project(session.current)
        project = apply_relink(session.current, review, choices, check_path=self.scope.read)
        return self._publish_verified(session, project, expected_revision)

    def _publish_verified(self, session, project, expected_revision):
        # Validate availability before publishing the replacement as one undo step.
        self.scope.scan(project)
        known = set(project.known_refs())
        sequences = [seq for seq in scan_project(project, check_path=self.scope.read) if SequenceRef.of(seq) in known]
        self.scope.sequences(sequences)
        session.set_catalog(sequences, project=project, expected_revision=expected_revision)
        return self._inspect(session)

    def project_close(self, session_id):
        self._session(session_id)
        if self._last_review and self._last_review[0] == session_id:
            self._last_review = None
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
        review = review_outputs(project, session.sequences, directory, name_template,
                                project_path=session.file.path if session.file else None)
        for destination in review.paths:
            self.scope.write(destination)
        self.scope.write(self.cache_root)
        return self.jobs.start_render(project, session.sequences, directory, overwrite=overwrite, validate_only=validate_only,
                                      name_template=review.template, review=review)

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
        if view not in ("source", "output"):
            raise ValueError("Preview view must be source or output.")
        if region is not None:
            region = validate_region(region)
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
            self._last_review = None
        self.jobs.close()
