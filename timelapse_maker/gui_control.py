"""Main-thread operations for an explicitly shared desktop window."""
import base64
from dataclasses import asdict
import hashlib
import json
import math
import os
from pathlib import Path
from uuid import uuid4

from .access import FileScope
from .operations import ConflictError, ProjectSession, apply_edit, requires_replacement
from .viewer import Viewport, result_viewer, viewport


def _object(value, keys):
    if not isinstance(value, dict) or set(value) - set(keys):
        raise ValueError('Unknown GUI arguments or fields.')
    return value


def _export_access(scope, review):
    """Keep the original paths for scope checks on start, polling and cancel."""
    paths = [('write', path) for path in review.paths]
    if hasattr(review, 'location'):
        # Corrected photos use a sibling staging directory before publication.
        paths.append(('write', review.location.directory))
    for _, path in paths:
        scope.write(path)
    return paths


class GuiControl:
    def __init__(self, window):
        self.window = window
        self.operation = None
        self.operation_project = None
        self.operation_paths = []

    def _scope(self, scope, project):
        try:
            scope.project(project)
            scope.sequences(self.window.sequences)
            if self.window.project_path:
                scope.read(self.window.project_path)
        except PermissionError:
            raise PermissionError('GUI project or catalog is outside the configured file roots.') from None

    def _pending_output(self):
        if hasattr(self.window, 'outputs'):
            from .variants_ui import pending_output_issue
            return pending_output_issue(self.window)

    def _unfinished(self):
        w = self.window
        return bool(self._pending_output() or getattr(getattr(w, 'history', None), '_group', None) is not None
                    or w._drag or getattr(w, '_cleanup_drag', None) or w._pending_crop_axis() is not None
                    or any(getattr(getattr(w, name, None), 'pending', None)
                           or getattr(getattr(w, name, None), '_drag', None) for name in
                           ('pan_zoom_editor', 'straighten_editor', 'transform_editor', 'warp_editor', 'lens_editor',
                            'trim_editor', 'retime_editor', 'deflicker_editor')))

    def _busy(self, *, allow_playback=False):
        w = self.window
        return bool(getattr(w, "_framing_transfer_busy", False) or getattr(w, "_cache_transfer", None)
                    or w._scan_busy or w._saving or w._rendering or self._unfinished()
                    or not allow_playback and (w._playback_building or w._playing or w.timeline_editor._resume is not None)
                    or self.operation and self.operation['state'] == 'running')

    def prepare_transfer(self, request):
        """Capture a transfer on GTK, project on the bridge worker and recheck before committing."""
        w = self.window
        args = _object(request['arguments'], {'session_id', 'expected_revision', 'patch'})
        history = w.history
        if getattr(w, '_closed', False) or self._busy():
            raise RuntimeError('GUI is busy or has unfinished edits. Finish the current operation first.')
        if args['session_id'] != history.session_id:
            raise ConflictError('GUI project session changed. Inspect again.')
        history._check_revision(args['expected_revision'])
        snapshot, current = w._project_from_ui(), history.current
        sequences, path = tuple(w.sequences), w.project_path
        def prepare():
            scope = FileScope(request['read_roots'], request['write_roots'])
            if path:
                scope.read(path)
            scope.project(current)
            scope.project(snapshot)
            scope.sequences(sequences)
            candidate = ProjectSession(snapshot)
            candidate.sequences = sequences
            apply_edit(candidate, args['patch'])
            scope.project(candidate.current)
            scope.sequences(sequences)
            def commit():
                if (getattr(w, '_closed', False) or self._busy() or w.history is not history
                        or w.project_path != path or len(w.sequences) != len(sequences)
                        or any(a is not b for a, b in zip(w.sequences, sequences))
                        or w.history.current is not current or w._project_from_ui() != snapshot):
                    raise ConflictError('The GUI changed during transfer. Inspect and try again.')
                self._gui_ranges(candidate.current)
                w.history.commit(candidate.current, expected_revision=args['expected_revision'])
                w._apply_project(w.history.current)
                return self.inspect()
            return commit
        return prepare

    def _viewer_area(self, view):
        w = self.window
        result = result_viewer(w)
        if view == 'output':
            return result
        if view == 'source':
            # Timing and some comparisons reuse this widget to show processed output.
            return w.preview_area if w.preview_area is not result else None
        raise ValueError('View must be source or output.')

    def inspect(self):
        w = self.window
        sequence = w._preview_sequence()
        views = {}
        for name in ('source', 'output'):
            area = self._viewer_area(name)
            visible = area is not None and area.get_mapped()
            view = viewport(w, area) if area is not None else w._viewports.get(w.preview_area, Viewport())
            views[name] = {**asdict(view), 'visible': visible, 'width': area.get_width() if visible else 0,
                           'height': area.get_height() if visible else 0}
        viewer = {
            'workspace': next((name for name, button in w.tabs.items() if button.get_active()), None),
            'clip_id': w.history.clip_id(w.active_ref) if w.active_ref is not None else None,
            'frame': w._preview_index,
            'frame_space': 'output' if w._preview_timing else 'source',
            'frame_count': w._preview_timing.output_frames if w._preview_timing else sequence.frame_count if sequence else 0,
            'preview_ready': (w.preview_pixbuf is not None and w._still_runner is None and w._still_pending is None
                              and not w._still_error and w._preview_path is not None and w._preview_path == w._shown_path),
            'playing': w._playing,
            'preparing_playback': w._playback_building or w._playback_pending is not None or w.timeline_editor._resume is not None,
            'viewports': views,
            'quality': w.proof.quality,
            'final_result': (w.tabs['Export'].get_active() or
                             w.tabs['Timing'].get_active() and not w._deflicker_visible() or
                             w.tabs['Framing'].get_active() and w.proof.final),
            'tool': w.inspector.active,
            'view_mode': w._view_mode,
            'comparison': w.tool_settings.mode or ('before' if w._comparing() else None),
        }
        state = {'session_id': w.history.session_id, 'revision': w.history.revision,
                 'project': {**w.history.inspect(), 'path': str(w.project_path) if w.project_path else None},
                 'viewer': viewer, 'busy': self._busy(),
                 'dirty': w.history.current != w.saved_project or self._unfinished(),
                 'activity': {'scanning': w._scan_busy, 'saving': w._saving, 'exporting': w._rendering},
                 'operation': {key: self.operation[key] for key in ('id', 'kind', 'state')} if self.operation else None}
        # Decode completion changes readiness, not the user's requested view.
        state['view_revision'] = hashlib.sha256(json.dumps(
            [state['session_id'], state['revision'],
             {key: value for key, value in viewer.items() if key != 'preview_ready'}],
            sort_keys=True).encode()).hexdigest()
        return state

    def __call__(self, request):
        w = self.window
        if getattr(w, '_closed', False):
            raise RuntimeError('GUI window is closed.')
        action = request['action']
        fields = {'inspect': (), 'edit': ('session_id', 'expected_revision', 'patch'),
                  'history': ('session_id', 'expected_revision', 'action'),
                  'viewer': ('session_id', 'expected_revision', 'expected_view_revision', 'patch'),
                  'capture': ('session_id', 'expected_revision', 'expected_view_revision', 'view'),
                  'file': ('session_id', 'expected_revision', 'action', 'path', 'overwrite', 'discard', 'review', 'choices', 'allow_upgrade'),
                  'playback': ('session_id', 'expected_revision', 'action'),
                  'export': ('session_id', 'expected_revision', 'action', 'overwrite'),
                  'operation': ('operation_id',)}
        if action not in fields:
            raise ValueError('Unknown GUI operation.')
        args = _object(request['arguments'], fields[action])
        if action == 'file':
            args = {'allow_upgrade': False, **args}
        if set(args) != set(fields[action]):
            raise ValueError('Missing GUI arguments.')
        scope = FileScope(request['read_roots'], request['write_roots'])
        if action == 'operation':
            return self._operation_status(args['operation_id'], scope)
        self._scope(scope, w.history.current)
        # A half-typed size is not a valid Project. Inspect the committed state
        # and still allow playback stop or cancellation of the frozen export.
        if not self._pending_output():
            self._scope(scope, w._project_from_ui())
        if action == 'inspect':
            return self.inspect()
        if args['session_id'] != w.history.session_id:
            raise ConflictError('GUI project session changed; inspect again.')
        w.history._check_revision(args['expected_revision'])
        if type(args['expected_revision']) is not int:
            raise ValueError('Expected revision must be an integer.')
        if action == 'playback' and args['action'] == 'stop':
            w.timeline_editor.cancel_resume()
            w.play_button.set_active(False)
            return self.inspect()
        if action == 'export' and args['action'] == 'cancel':
            if type(args['overwrite']) is not bool:
                raise ValueError('Export overwrite must be a boolean.')
            project = getattr(w, '_export_snapshot', None)
            review = getattr(w, '_export_review', None)
            if not w._rendering or project is None or review is None:
                raise ValueError('No immediate GUI export is running. Cancel queued jobs through the delivery queue.')
            if not self.operation or self.operation['kind'] != 'export' or self.operation['state'] != 'running':
                self._scope(scope, project)
                w._export_completion = self._begin('export', project, _export_access(scope, review))
            self._operation_status(self.operation['id'], scope)
            w._cancel()
            return self._operation_status(self.operation['id'], scope)
        allow_playback = action == 'export' and args['action'] == 'start'
        if self._busy(allow_playback=allow_playback):
            raise RuntimeError('GUI is busy or has unfinished edits; finish or stop the active operation first.')
        if action in {'viewer', 'capture'} and args['expected_view_revision'] != self.inspect()['view_revision']:
            raise ConflictError('GUI viewer changed; inspect again.')
        if action == 'file':
            return self._file(args, scope)
        if action == 'export':
            return self._export(args, scope)
        if action == 'playback':
            if args['action'] != 'start':
                raise ValueError('Playback action must be start or stop.')
            if not w.play_button.get_sensitive() or w._playback_sequence() is None:
                raise ValueError('Choose a playable clip in a visible viewer first.')
            w.play_button.set_active(True)
            if not w.play_button.get_active():
                raise RuntimeError('Playback was not admitted; inspect the GUI status before retrying.')
            return self.inspect()
        if action == 'edit':
            candidate = ProjectSession(w._project_from_ui())
            candidate.sequences = tuple(w.sequences)
            apply_edit(candidate, args['patch'])
            self._scope(scope, candidate.current)
            self._gui_ranges(candidate.current)
            w.history.commit(candidate.current, expected_revision=args['expected_revision'])
            if 'duplicate_edit' in args['patch']:
                w._apply_duplicated_project(w.history.current)
            else:
                w._apply_project(w.history.current)
        elif action == 'history':
            direction = args['action']
            if direction not in {'undo', 'redo'}:
                raise ValueError('History action must be undo or redo.')
            stack = getattr(w.history, '_' + direction)
            if stack:
                self._scope(scope, stack[-1])
                self._gui_ranges(stack[-1])
            getattr(w, '_' + direction + '_project')()
        elif action == 'viewer':
            self._viewer(args['patch'])
        else:
            return self._capture(args['view'])
        return self.inspect()

    def _begin(self, kind, project, paths=()):
        self.operation_project = project
        self.operation_paths = list(paths)
        self.operation = {'id': str(uuid4()), 'kind': kind, 'state': 'running', 'result': None}
        identifier = self.operation['id']
        def complete(result, error):
            if not self.operation or self.operation['id'] != identifier:
                return
            result = result or {}
            if error:
                result = {'success': False, 'message': str(error)[:4096]}
            cancelled = result.get('cancelled', False) or bool(error and 'cancelled' in str(error).lower())
            self.operation['state'] = 'cancelled' if cancelled else 'failed' if error or result.get('success') is False else 'succeeded'
            self.operation['result'] = result
            if self.operation['state'] == 'succeeded' and kind in {'new', 'open', 'import', 'add', 'relink'}:
                self.operation_project = self.window.history.current
        return complete

    def _operation_status(self, identifier, scope):
        if not self.operation or identifier != self.operation['id']:
            raise ValueError('Unknown or expired GUI operation ID.')
        self._scope(scope, self.operation_project)
        for mode, path in self.operation_paths:
            try:
                getattr(scope, mode)(path)
            except PermissionError:
                raise PermissionError('GUI operation is outside the configured file roots.') from None
        result = dict(self.operation)
        if result['kind'] == 'export' and result['state'] == 'running':
            w = self.window
            result['progress'] = {'fraction': w.progress.get_fraction(), 'message': w.progress.get_text(),
                                  'current_fraction': w.current_progress.get_fraction(),
                                  'current_message': w.current_progress.get_text()}
        return result

    def _file(self, args, scope):
        from .app import _ScanRequest
        w = self.window
        kind = args['action']
        if kind not in {'new', 'open', 'import', 'add', 'save', 'relink_review', 'relink'}:
            raise ValueError('Unknown GUI file action.')
        if type(args['overwrite']) is not bool or type(args['discard']) is not bool:
            raise ValueError('Overwrite/discard must be booleans.')
        if type(args.get('allow_upgrade', False)) is not bool or args.get('allow_upgrade') and kind != 'save':
            raise ValueError('allow_upgrade must be a boolean and applies only to save.')
        if args['overwrite'] and kind != 'save' or args['discard'] and kind not in {'new', 'open', 'import'}:
            raise ValueError('Overwrite applies to save; discard applies to new/open/import.')
        if kind not in {'relink', 'relink_review'} and (args['review'] is not None or args['choices'] is not None):
            raise ValueError('Review/choices apply only to relinking.')
        if kind == 'relink_review' and args['choices'] is not None:
            raise ValueError('Review does not accept relink choices.')
        if kind in {'new', 'relink'} and args['path'] is not None:
            raise ValueError('This file action does not accept a path.')
        project = w._project_from_ui()
        if kind in {'new', 'open', 'import'} and project != w.saved_project and not args['discard']:
            raise ValueError('GUI has unsaved changes; save first or explicitly set discard=true.')
        path = None
        if args['path'] is not None:
            path = (scope.write if kind == 'save' else scope.read)(args['path'])
        if kind in {'open', 'import', 'add', 'relink_review'} and path is None:
            raise ValueError('This file action requires an absolute path.')
        if kind == 'import' and not args['discard'] and requires_replacement(project, path):
            raise ValueError('Import would replace the current sequences and edits. Explicitly set discard=true.')
        paths = [('write' if kind == 'save' else 'read', path)] if path else []
        if kind == 'save':
            path = path or (scope.write(w.project_path) if w.project_path else None)
            if path is None:
                raise ValueError('Choose a project path for Save As.')
            if (w._project_file and path != w._project_file.path
                    and (args['path'] is None or Path(args['path']).expanduser().absolute() == w._project_file.path)):
                raise ValueError('The project folder changed. Reopen or save to a new file.')
            from .cli import _preview_replaces_source
            if _preview_replaces_source(project, w.sequences, path):
                raise ValueError('A project cannot replace a source frame.')
            if w._project_file is None or w._project_file.path != path:
                if os.path.lexists(path) and not args['overwrite']:
                    raise FileExistsError('Project exists; explicit overwrite is required.')
            complete = self._begin('save', project, [('write', path)])
            w._write_project(path, overwrite=args['overwrite'], completion=complete, scope=scope,
                             allow_upgrade=args.get('allow_upgrade', False))
            return self._operation_status(self.operation['id'], scope)
        if kind == 'new':
            complete = self._begin('new', project)
            w._reset_project()
            complete({'session_id': w.history.session_id, 'revision': w.history.revision}, None)
            return self._operation_status(self.operation['id'], scope)
        review = args['review']
        if kind == 'relink_review':
            if not isinstance(review, dict) or set(review) != {'old_path'}:
                raise ValueError('Relink review requires review={old_path: absolute path}.')
            old = scope.read(review['old_path'])
            review = {'old_path': str(old), 'new_path': str(path)}
            paths.append(('read', old))
        if kind == 'relink':
            if not isinstance(review, dict) or not isinstance(args['choices'], dict):
                raise ValueError('Relink requires a review object and choices.')
            for key in ('old_path', 'new_path'):
                paths.append(('read', scope.read(review.get(key))))
            for target in args['choices'].values(): paths.append(('read', scope.read(target)))
        complete = self._begin(kind, project, paths)
        def validate(candidate):
            if self._unfinished(): raise RuntimeError('Finish GUI edits before applying a file operation.')
            self._scope(scope, candidate)
            self._gui_ranges(candidate)
        request = _ScanRequest(kind.replace('_', '-'), root=str(path) if kind in {'import', 'add'} else '',
            path=path if kind == 'open' else None, project=project, review=review, choices=args['choices'],
            replace_existing=kind == 'import' and args['discard'],
            revision=w.history.revision, session_id=w.history.session_id, scope=scope,
            completion=complete, validate=validate)
        w._request_scan(request)
        return self._operation_status(self.operation['id'], scope)

    def _export(self, args, scope):
        from .photo_export import review_photo_output
        from .rendering import review_outputs
        from .variants import active
        w = self.window
        if args['action'] != 'start' or type(args['overwrite']) is not bool:
            raise ValueError('Export action must be start/cancel with a boolean overwrite.')
        project = w._project_from_ui()
        if active(project).kind == 'photos':
            review = review_photo_output(project, w.sequences, project.output_folder, project_path=w.project_path)
        else:
            review = review_outputs(project, w.sequences, project.output_folder, project_path=w.project_path)
        paths = _export_access(scope, review)
        for path in review.paths:
            if os.path.lexists(path) and not args['overwrite']:
                raise FileExistsError('Export exists; explicit overwrite is required.')
        complete = self._begin('export', project, paths)
        w._render_selected(overwrite=args['overwrite'], completion=complete, reviewed=review)
        if not w._rendering and self.operation['state'] == 'running':
            complete(None, 'GUI export was not admitted.')
        return self._operation_status(self.operation['id'], scope)

    def _gui_ranges(self, project):
        # GTK spin controls must not silently clamp a headless edit on application.
        w = self.window
        for settings in [project.settings, *(project.settings_for(ref) for ref in project.known_refs())]:
            for name in ('input_fps', 'output_fps', 'crf', 'retime_speed', 'crop_x', 'crop_y'):
                adjustment = getattr(w, name).get_adjustment()
                if not adjustment.get_lower() <= getattr(settings, name) <= adjustment.get_upper():
                    raise ValueError(f'{name} is outside the GUI control range.')

    def _viewer(self, patch):
        w = self.window
        patch = _object(patch, ('workspace', 'clip_id', 'frame', 'view', 'zoom', 'pan'))
        actions = set(patch) - {'view'}
        if len(actions) != 1 or ('view' in patch and not actions <= {'zoom', 'pan'}):
            raise ValueError('Choose exactly one viewer action; view is only used with zoom or pan.')
        if 'workspace' in patch:
            if patch['workspace'] not in {'Sequences', 'Framing', 'Timing', 'Export'}:
                raise ValueError('Workspace must be Sequences, Framing, Timing or Export.')
            w.tabs[patch['workspace']].set_active(True)
            return
        if 'clip_id' in patch:
            if not isinstance(patch['clip_id'], str):
                raise ValueError('clip_id must be a persisted clip UUID.')
            ref = w.history.resolve_clip(patch['clip_id'])
            if ref not in w._sequence_indices:
                raise ValueError('The selected clip is offline.')
            w.sequence_selection.set_selected(w._sequence_indices[ref])
            return
        if 'frame' in patch:
            frame = patch['frame']; count = self.inspect()['viewer']['frame_count']
            if type(frame) is not int or not 0 <= frame < count:
                raise ValueError('Frame is outside the current clip/viewer range.')
            w.preview_slider.set_value(frame)
            return
        area = self._viewer_area(patch.get('view', 'source'))
        if area is None or not w._viewer_zoomable() or not area.get_mapped() or w.preview_pixbuf is None:
            raise ValueError('Open the requested source or output viewer with a loaded photo first.')
        if 'zoom' in patch:
            choices = {'fit': 'fit', 'actual': 'actual', 'in': 2, 'out': .5}
            if not isinstance(patch['zoom'], str) or patch['zoom'] not in choices:
                raise ValueError('Zoom must be fit, actual, in or out.')
            w._viewer_zoom(area, choices[patch['zoom']])
        else:
            pan = patch['pan']
            if (not isinstance(pan, list) or len(pan) != 2 or any(type(v) not in (int, float)
                    or not math.isfinite(v) or abs(v) > 32768 for v in pan)):
                raise ValueError('Pan requires two finite screen-pixel offsets between -32768 and 32768.')
            w._viewer_pan_begin(area)
            w._viewer_pan(area, *pan)
            w._queue_detail()

    def _capture(self, view):
        from gi.repository import Graphene, Gtk
        w = self.window
        area = self._viewer_area(view)
        if area is None or not area.get_mapped() or not self.inspect()['viewer']['preview_ready']:
            raise RuntimeError('Viewer is hidden or still loading; inspect and retry when ready.')
        width, height = area.get_width(), area.get_height()
        if not 0 < width * height <= 4_000_000:
            raise ValueError('Viewer capture exceeds four million pixels; reduce the window size.')
        capture = Gtk.Snapshot()
        # GtkWidgetPaintable includes the viewport's CSS border. Asking it to fit
        # that into the content size resamples every pixel, even at 1:1.
        paintable = Gtk.WidgetPaintable.new(area)
        outer_w, outer_h = paintable.get_intrinsic_width(), paintable.get_intrinsic_height()
        paintable.snapshot(capture, outer_w, outer_h)
        node = capture.to_node()
        if node is None:
            raise RuntimeError('Viewer has not drawn yet; inspect and retry.')
        content = Graphene.Rect().init((outer_w - width) // 2, (outer_h - height) // 2, width, height)
        texture = w.get_renderer().render_texture(node, content)
        png = texture.save_to_png_bytes().get_data()
        if len(png) > 2 * 1024**2:
            raise ValueError('Viewer PNG exceeds 2 MiB; reduce the window size.')
        return {'session_id': w.history.session_id, 'revision': w.history.revision,
                'view_revision': self.inspect()['view_revision'], 'view': view,
                'width': texture.get_width(), 'height': texture.get_height(),
                'mime_type': 'image/png', 'png_base64': base64.b64encode(png).decode('ascii')}
