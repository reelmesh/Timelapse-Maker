from __future__ import annotations

from collections import deque
from pathlib import Path
import threading
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, VERSION
from .engine import CODECS, RETIME_PRESETS, RenderSettings, Sequence, ffmpeg_command, retime_source_position, scan_tree
from .monitoring import get_cpu_usage, get_gpu_usage, get_memory_usage
from .presets import find_preset, import_legacy_presets, load_preset, save_preset
from .project import Project, ProjectHistory, SequenceRef, load_project, relink_path, save_project
from .proxy import build_preview, preview_frames, preview_ready, preview_spec
from .runner import FFmpegRunner


class TimelapseMaker(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.window: MainWindow | None = None
        self.connect("activate", self._activate)

    def _activate(self, app: Adw.Application) -> None:
        import_legacy_presets()
        if self.window is None:
            self.window = MainWindow(app)
        self.window.present()


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME, default_width=1180, default_height=760)
        self.sequences: list[Sequence] = []
        self.checks: list[Gtk.CheckButton] = []
        self.runner: FFmpegRunner | None = None
        self.project_path: Path | None = None
        self.history = ProjectHistory()
        self.saved_project = self.history.current
        self._missing_paths: list[str] = []
        self._applying_project = False
        self._preview_index = 0
        self.preview_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._playing = False
        self._rendering = False
        self._cancel_requested = False
        self._building_preview = False
        self._preview_is_transcoded = False
        self._preview_sig: tuple | None = None
        self._preview_frames: list = []
        self._draw_times: deque[float] = deque()
        self._peak_cpu: float | None = None
        self._peak_mem: float | None = None
        self._peak_gpu: float | None = None
        self._gpu_name: str | None = None
        self._gpu_value: float | None = None
        self._gpu_probe_active = False
        self.settings_store = _settings_store()
        self._build_actions()
        self._build_ui()
        initial_project = self._project_from_ui()
        self.history = ProjectHistory(initial_project)
        self.saved_project = initial_project
        self._refresh_document_state()
        self.connect("close-request", self._close_requested)
        GLib.timeout_add_seconds(1, self._update_monitoring)

    def _build_actions(self) -> None:
        for name, callback in {
            "new-project": self._new_project,
            "open-project": self._open_project,
            "save-project": self._save_project_file,
            "undo": self._undo_project,
            "redo": self._redo_project,
            "preferences": self._show_preferences,
        }.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", callback)
            self.add_action(action)

        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._show_about)
        self.add_action(about)

        cancel = Gio.SimpleAction.new("cancel", None)
        cancel.connect("activate", lambda *_: self._cancel())
        self.add_action(cancel)

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.window_title = Adw.WindowTitle(title=APP_NAME, subtitle="Untitled project")
        header.set_title_widget(self.window_title)
        for icon, action, tip in [
            ("document-new-symbolic", "win.new-project", "New project"),
            ("document-open-symbolic", "win.open-project", "Open project"),
            ("document-save-symbolic", "win.save-project", "Save project"),
            ("edit-undo-symbolic", "win.undo", "Undo"),
            ("edit-redo-symbolic", "win.redo", "Redo"),
        ]:
            button = Gtk.Button(icon_name=icon, tooltip_text=tip)
            button.set_action_name(action)
            header.pack_start(button)
        about_button = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About")
        about_button.set_action_name("win.about")
        header.pack_end(about_button)
        prefs_button = Gtk.Button(icon_name="emblem-system-symbolic", tooltip_text="Preferences")
        prefs_button.set_action_name("win.preferences")
        header.pack_end(prefs_button)
        toolbar.add_top_bar(header)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        toolbar.set_content(root)
        self.set_content(toolbar)

        self.toast_overlay = Adw.ToastOverlay()
        root.append(self.toast_overlay)
        content = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, wide_handle=True)
        self.toast_overlay.set_child(content)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=False)
        left.set_size_request(380, -1)
        left_scroll = Gtk.ScrolledWindow(child=left, hscrollbar_policy=Gtk.PolicyType.NEVER)
        left_scroll.set_size_request(400, -1)
        content.set_start_child(left_scroll)

        self.input_entry = _entry("Image folder")
        self.output_entry = _entry("Output folder")
        if _settings_get_bool(self.settings_store, "restore-last-folders", True):
            self.input_entry.set_text(_settings_get_string(self.settings_store, "last-input-folder"))
            self.output_entry.set_text(_settings_get_string(self.settings_store, "last-output-folder"))
        browse_input = Gtk.Button(label="Choose Input")
        browse_input.connect("clicked", lambda *_: self._choose_folder(self.input_entry))
        browse_output = Gtk.Button(label="Choose Output")
        browse_output.connect("clicked", lambda *_: self._choose_folder(self.output_entry))
        scan = Gtk.Button(label="Scan")
        scan.add_css_class("suggested-action")
        scan.connect("clicked", lambda *_: self._scan())
        build_preview = Gtk.Button(label="Build Preview")
        build_preview.connect("clicked", lambda *_: self._build_preview())
        self.preview_build_progress = Gtk.ProgressBar()
        self.preview_build_progress.set_show_text(False)
        self.preview_build_progress.set_size_request(-1, 5)
        self.preview_build_progress.set_fraction(0)

        for widget in (self.input_entry, browse_input, self.output_entry, browse_output, scan, build_preview, self.preview_build_progress):
            left.append(widget)

        self.codec_combo = Gtk.ComboBoxText()
        for codec in CODECS.values():
            self.codec_combo.append(codec.id, codec.label)
        self.codec_combo.set_active_id("h264_mp4")
        self.scale_combo = Gtk.ComboBoxText()
        for key, label in {"original": "Original", "6k": "6K width", "4k": "4K width", "1080p": "1080p width", "720p": "720p width", "custom": "Custom"}.items():
            self.scale_combo.append(key, label)
        self.scale_combo.set_active_id("original")
        self.input_fps = Gtk.SpinButton.new_with_range(0.1, 120, 1)
        self.input_fps.set_value(24)
        self.output_fps = Gtk.SpinButton.new_with_range(1, 120, 1)
        self.output_fps.set_value(24)
        self.crf = Gtk.SpinButton.new_with_range(0, 63, 1)
        self.crf.set_value(23)
        self.preset_entry = _entry("Preset name")
        self.custom_width = _entry("Blank = input width")
        self.custom_height = _entry("Blank = input height")
        self.basename_entry = _entry("Optional output base name")
        self.crop_enabled = Gtk.CheckButton(label="Crop")
        self.crop_x = Gtk.SpinButton.new_with_range(0, 16384, 1)
        self.crop_y = Gtk.SpinButton.new_with_range(0, 16384, 1)
        self.crop_width = _entry("Crop width")
        self.crop_height = _entry("Crop height")
        self.retime_enabled = Gtk.CheckButton(label="Retime")
        self.retime_speed = Gtk.SpinButton.new_with_range(0.1, 8, 0.1)
        self.retime_speed.set_value(1)
        self.retime_preset = Gtk.ComboBoxText()
        for pid, (label, _f) in RETIME_PRESETS.items():
            self.retime_preset.append(pid, label)
        self.retime_preset.set_active_id("linear")
        for widget in (self.input_entry, self.output_entry, self.custom_width, self.custom_height, self.basename_entry):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.crop_width, self.crop_height):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.codec_combo, self.scale_combo, self.retime_preset):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.input_fps, self.output_fps, self.crf, self.crop_x, self.crop_y, self.retime_speed):
            widget.connect("value-changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.crop_enabled, self.retime_enabled):
            widget.connect("toggled", lambda *_: self._commit_project_from_ui())
        # live preview: retime curve and crop toggle refresh the scrubbed frame immediately
        for widget, signal in (
            (self.retime_preset, "changed"),
            (self.retime_enabled, "toggled"),
            (self.crop_enabled, "toggled"),
        ):
            widget.connect(signal, lambda *_: self._update_preview())

        grid = Gtk.Grid(row_spacing=8, column_spacing=8)
        for row, (label, widget) in enumerate(
            [
                ("Codec", self.codec_combo),
                ("Scale", self.scale_combo),
                ("Input FPS", self.input_fps),
                ("Output FPS", self.output_fps),
                ("CRF", self.crf),
                ("Custom W", self.custom_width),
                ("Custom H", self.custom_height),
                ("Base name", self.basename_entry),
                ("Crop X", self.crop_x),
                ("Crop Y", self.crop_y),
                ("Crop W", self.crop_width),
                ("Crop H", self.crop_height),
                ("Retime Speed", self.retime_speed),
                ("Retime Curve", self.retime_preset),
            ]
        ):
            grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
        left.append(grid)
        left.append(self.crop_enabled)
        left.append(self.retime_enabled)
        self._refresh_control_sensitivity()

        preset_box = Gtk.Box(spacing=6)
        save = Gtk.Button(label="Save Preset")
        save.connect("clicked", lambda *_: self._save_preset())
        load = Gtk.Button(label="Load Preset")
        load.connect("clicked", lambda *_: self._load_preset())
        preset_box.append(self.preset_entry)
        preset_box.append(save)
        preset_box.append(load)
        left.append(preset_box)

        self.render_button = Gtk.Button(label="Render Selected")
        self.render_button.add_css_class("suggested-action")
        self.render_button.connect("clicked", lambda *_: self._render_selected())
        cancel = Gtk.Button(label="Cancel")
        cancel.set_action_name("win.cancel")
        left.append(self.render_button)
        left.append(cancel)

        self.monitor_label = Gtk.Label(label="CPU -, Memory -, GPU -", xalign=0)
        left.append(self.monitor_label)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_end_child(right)
        self.preview_area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.preview_area.set_size_request(480, 270)
        self.preview_area.set_draw_func(self._draw_preview)
        self.preview_label = Gtk.Label(label="Preview appears after scan", xalign=0)
        self.preview_slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.preview_slider.set_draw_value(False)
        self.preview_slider.connect("value-changed", lambda *_: self._preview_scrubbed())
        preview_controls = Gtk.Box(spacing=6)
        start_button = Gtk.Button(icon_name="go-first-symbolic", tooltip_text="Go to start")
        start_button.connect("clicked", lambda *_: self._preview_to_start())
        previous = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous frame")
        previous.connect("clicked", lambda *_: self._step_preview(-1))
        self.play_button = Gtk.ToggleButton(icon_name="media-playback-start-symbolic", tooltip_text="Play preview")
        self.play_button.connect("toggled", lambda *_: self._toggle_preview_playback())
        next_button = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next frame")
        next_button.connect("clicked", lambda *_: self._step_preview(1))
        for widget in (start_button, previous, self.play_button, next_button):
            preview_controls.append(widget)
        controls_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        left_spacer = Gtk.Box()
        left_spacer.set_hexpand(True)
        right_spacer = Gtk.Box()
        right_spacer.set_hexpand(True)
        controls_row.append(left_spacer)
        controls_row.append(preview_controls)
        controls_row.append(right_spacer)
        self.retime_graph = Gtk.DrawingArea(height_request=80)
        self.retime_graph.set_draw_func(self._draw_retime_graph)
        right.append(self.preview_area)
        right.append(self.preview_label)
        right.append(self.preview_slider)
        right.append(controls_row)
        right.append(self.retime_graph)
        self._refresh_control_sensitivity()
        self.sequence_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        scroll = Gtk.ScrolledWindow(child=self.sequence_list, vexpand=True)
        scroll.set_min_content_height(160)
        right.append(scroll)
        self.progress = Gtk.ProgressBar()
        right.append(self.progress)
        self.log = Gtk.TextView(editable=False, monospace=True, vexpand=False)
        self.log.set_size_request(-1, 180)
        right.append(Gtk.ScrolledWindow(child=self.log))

    def _settings(self) -> RenderSettings:
        return RenderSettings(
            input_fps=self.input_fps.get_value(),
            output_fps=self.output_fps.get_value(),
            codec_id=self.codec_combo.get_active_id() or "h264_mp4",
            crf=self.crf.get_value_as_int(),
            scale=self.scale_combo.get_active_id() or "original",
            custom_width=_optional_int(self.custom_width.get_text()),
            custom_height=_optional_int(self.custom_height.get_text()),
            output_basename=self.basename_entry.get_text(),
            crop_enabled=self.crop_enabled.get_active(),
            crop_x=self.crop_x.get_value_as_int(),
            crop_y=self.crop_y.get_value_as_int(),
            crop_width=_optional_int(self.crop_width.get_text()),
            crop_height=_optional_int(self.crop_height.get_text()),
            retime_enabled=self.retime_enabled.get_active(),
            retime_speed=self.retime_speed.get_value(),
            retime_preset=self.retime_preset.get_active_id() or "linear",
        )

    def _project_from_ui(self) -> Project:
        selected = tuple(
            SequenceRef(str(sequence.directory), sequence.prefix, sequence.suffix, sequence.first_number, sequence.digits)
            for sequence, check in zip(self.sequences, self.checks)
            if check.get_active()
        )
        return Project(
            input_folder=self.input_entry.get_text(),
            output_folder=self.output_entry.get_text(),
            settings=self._settings(),
            selected_sequences=selected,
        )

    def _commit_project_from_ui(self) -> None:
        if not self._applying_project:
            self.history.commit(self._project_from_ui())
            if hasattr(self, "retime_graph"):
                self.retime_graph.queue_draw()
            self._refresh_control_sensitivity()
            self._refresh_document_state()

    def _apply_project(self, project: Project) -> None:
        self._applying_project = True
        try:
            self.input_entry.set_text(project.input_folder)
            self.output_entry.set_text(project.output_folder)
            self._apply_render_settings(project.settings)
            self._sync_sequence_selection(project)
        finally:
            self._applying_project = False
        self._refresh_control_sensitivity()
        self.retime_graph.queue_draw()
        self._refresh_document_state()

    def _apply_render_settings(self, settings: RenderSettings) -> None:
        self.codec_combo.set_active_id(settings.codec_id)
        self.scale_combo.set_active_id(settings.scale)
        self.input_fps.set_value(settings.input_fps)
        self.output_fps.set_value(settings.output_fps)
        self.crf.set_value(settings.crf)
        self.custom_width.set_text("" if settings.custom_width is None else str(settings.custom_width))
        self.custom_height.set_text("" if settings.custom_height is None else str(settings.custom_height))
        self.basename_entry.set_text(settings.output_basename)
        self.crop_enabled.set_active(settings.crop_enabled)
        self.crop_x.set_value(settings.crop_x)
        self.crop_y.set_value(settings.crop_y)
        self.crop_width.set_text("" if settings.crop_width is None else str(settings.crop_width))
        self.crop_height.set_text("" if settings.crop_height is None else str(settings.crop_height))
        self.retime_enabled.set_active(settings.retime_enabled)
        self.retime_speed.set_value(settings.retime_speed)
        self.retime_preset.set_active_id(settings.retime_preset)

    def _clear_sequences(self) -> None:
        self.sequences.clear()
        self.checks.clear()
        self._preview_index = 0
        while child := self.sequence_list.get_first_child():
            self.sequence_list.remove(child)
        self._update_preview()

    def _sync_sequence_selection(self, project: Project) -> None:
        selected = {(ref.directory, ref.prefix, ref.suffix, ref.first_number, ref.digits) for ref in project.selected_sequences}
        if not selected:
            return
        for sequence, check in zip(self.sequences, self.checks):
            key = (str(sequence.directory), sequence.prefix, sequence.suffix, sequence.first_number, sequence.digits)
            check.set_active(key in selected)

    def _scan(self) -> None:
        self.sequences = scan_tree(self.input_entry.get_text())
        self.checks.clear()
        while child := self.sequence_list.get_first_child():
            self.sequence_list.remove(child)
        for sequence in self.sequences:
            check = Gtk.CheckButton(label=f"{sequence.directory.name}: {sequence.prefix}{sequence.first_number:0{sequence.digits}d}{sequence.suffix} ({sequence.frame_count} frames)")
            check.set_active(True)
            check.connect("toggled", lambda *_: self._sequence_toggled())
            self.checks.append(check)
            self.sequence_list.append(check)
        self._sync_sequence_selection(self.history.current)
        self._commit_project_from_ui()
        self._update_preview()
        self._toast(f"Found {len(self.sequences)} sequence(s).")

    def _render_selected(self) -> None:
        if self._rendering:
            self._toast("A render is already running.")
            return
        selected = [sequence for sequence, check in zip(self.sequences, self.checks) if check.get_active()]
        if not selected:
            self._toast("No sequences selected.")
            return
        output_text = self.output_entry.get_text()
        if not output_text.strip():
            self._toast("Choose an output folder.")
            return
        try:
            output_dir = Path(output_text).expanduser()
            settings = self._settings()
            ffmpeg_command(selected[0], output_dir, settings)
            output_dir.mkdir(parents=True, exist_ok=True)
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Cannot start render: {error}")
            return
        self._rendering = True
        self._cancel_requested = False
        self._peak_cpu = self._peak_mem = self._peak_gpu = None
        self.runner = FFmpegRunner()
        self.render_button.set_sensitive(False)
        try:
            threading.Thread(target=self._render_worker, args=(selected, output_dir, settings), daemon=True).start()
        except RuntimeError as error:
            self._render_finished(f"Cannot start render: {error}")

    def _render_worker(self, selected: list[Sequence], output_dir: Path, settings: RenderSettings) -> None:
        message = "Render queue finished."
        try:
            for index, sequence in enumerate(selected, start=1):
                if self._cancel_requested:
                    message = "Render cancelled."
                    break
                command, destination = ffmpeg_command(sequence, output_dir, settings)
                GLib.idle_add(self._append_log, f"Rendering {destination.name}")
                assert self.runner is not None
                code = self.runner.run(command, sequence.frame_count, lambda frame, total: GLib.idle_add(self._progress, frame, total), lambda msg: GLib.idle_add(self._append_log, msg))
                if code != 0:
                    message = "Render cancelled." if self._cancel_requested else f"FFmpeg failed for {destination.name}."
                    break
                GLib.idle_add(self._progress, index, len(selected))
        except Exception as error:
            message = f"Render failed: {error}"
        finally:
            GLib.idle_add(self._render_finished, message)

    def _cancel(self) -> None:
        if self._rendering and self.runner:
            self._cancel_requested = True
            self.runner.cancel()
            self._toast("Cancellation requested.")

    def _close_requested(self, *_: object) -> bool:
        self._cancel()
        return False

    def _save_preset(self) -> None:
        try:
            path = save_preset(self.preset_entry.get_text() or "Default", self._settings())
            self._toast(f"Saved {path.name}.")
        except (OSError, ValueError) as error:
            self._toast(f"Could not save preset: {error}")

    def _load_preset(self) -> None:
        name = self.preset_entry.get_text().strip() or "Default"
        try:
            path = find_preset(name)
            if path is None:
                self._toast(f"No preset named {name!r}.")
                return
            settings = load_preset(path)
            current = self._project_from_ui()
            project = Project(current.input_folder, current.output_folder, settings, current.selected_sequences)
            self.history.commit(project)
            self._apply_project(project)
            self._toast(f"Loaded {path.name}.")
        except (OSError, ValueError, TypeError) as error:
            self._toast(f"Could not load preset: {error}")

    def _new_project(self, *_: object) -> None:
        self.project_path = None
        self.history = ProjectHistory()
        self.saved_project = self.history.current
        self._apply_project(self.history.current)
        self._clear_sequences()
        self._toast("New project.")

    def _open_project(self, *_: object) -> None:
        dialog = Gtk.FileDialog(title="Open project")
        dialog.open(self, None, self._project_opened)

    def _project_opened(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.open_finish(result)
            if not file or not file.get_path():
                return
            project_path = Path(file.get_path())
            project = load_project(project_path)
            self.project_path = project_path
            self.history = ProjectHistory(project)
            self.saved_project = project
            self._clear_sequences()
            self._apply_project(project)
            missing = project.missing_paths()
            if missing:
                self._show_missing_paths(missing)
            else:
                self._toast(f"Opened {self.project_path.name}.")
        except (GLib.Error, OSError, ValueError, TypeError, KeyError) as error:
            self._toast(f"Could not open project: {error}")

    def _show_missing_paths(self, paths: list[str]) -> None:
        self._missing_paths = paths
        names = ", ".join(Path(path).name for path in paths)
        dialog = Adw.AlertDialog(heading="Project paths need updating", body=f"Missing: {names}")
        dialog.add_response("choose", "Choose Folder")
        dialog.add_response("ok", "OK")
        dialog.connect("response", self._missing_path_response)
        dialog.present(self)

    def _missing_path_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response != "choose" or not self._missing_paths:
            return
        dialog = Gtk.FileDialog(title=f"Replace {Path(self._missing_paths[0]).name}")
        dialog.select_folder(self, None, self._replacement_folder_chosen)

    def _replacement_folder_chosen(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            folder = dialog.select_folder_finish(result)
            if not folder or not folder.get_path() or not self._missing_paths:
                return
            project = relink_path(self.history.current, self._missing_paths[0], folder.get_path())
            self.history.commit(project)
            self._apply_project(project)
            self._missing_paths = project.missing_paths()
            if self._missing_paths:
                self._show_missing_paths(self._missing_paths)
            else:
                self._toast("Project paths updated.")
        except GLib.Error:
            pass

    def _save_project_file(self, *_: object) -> None:
        project = self._project_from_ui()
        if self.project_path:
            try:
                save_project(project, self.project_path)
                self.saved_project = project
                self._refresh_document_state()
                self._toast(f"Saved {self.project_path.name}.")
            except (OSError, ValueError) as error:
                self._toast(f"Could not save project: {error}")
            return
        dialog = Gtk.FileDialog(title="Save project")
        dialog.set_initial_name("timelapse.tlmaker")
        dialog.save(self, None, self._project_saved)

    def _project_saved(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.save_finish(result)
            if file and file.get_path():
                project_path = Path(file.get_path())
                project = self._project_from_ui()
                save_project(project, project_path)
                self.project_path = project_path
                self.saved_project = project
                self._refresh_document_state()
                self._toast(f"Saved {self.project_path.name}.")
        except (GLib.Error, OSError, ValueError) as error:
            self._toast(f"Could not save project: {error}")

    def _undo_project(self, *_: object) -> None:
        self._apply_project(self.history.undo())
        self._toast("Undo.")

    def _redo_project(self, *_: object) -> None:
        self._apply_project(self.history.redo())
        self._toast("Redo.")

    def _refresh_document_state(self) -> None:
        if not hasattr(self, "window_title"):
            return
        dirty = self.history.current != self.saved_project
        name = self.project_path.name if self.project_path else "Untitled project"
        self.window_title.set_subtitle(f"{name}{' *' if dirty else ''}")
        for name, enabled in {
            "save-project": dirty or self.project_path is None,
            "undo": self.history.can_undo,
            "redo": self.history.can_redo,
        }.items():
            action = self.lookup_action(name)
            if action:
                action.set_enabled(enabled)

    def _refresh_control_sensitivity(self) -> None:
        if not hasattr(self, "crop_enabled"):
            return
        for widget in (self.crop_x, self.crop_y, self.crop_width, self.crop_height):
            widget.set_sensitive(self.crop_enabled.get_active())
        self.retime_speed.set_sensitive(self.retime_enabled.get_active())
        self.retime_preset.set_sensitive(self.retime_enabled.get_active())
        if hasattr(self, "retime_graph"):
            self.retime_graph.set_sensitive(self.retime_enabled.get_active())

    def _sequence_toggled(self) -> None:
        self._commit_project_from_ui()
        self._preview_index = 0
        self._update_preview()

    def _preview_sequence(self) -> Sequence | None:
        for sequence, check in zip(self.sequences, self.checks):
            if check.get_active():
                return sequence
        return self.sequences[0] if self.sequences else None

    def _update_preview(self) -> None:
        sequence = self._preview_sequence()
        if not sequence:
            self.preview_label.set_label("Preview appears after scan")
            self.preview_pixbuf = None
            self._preview_is_transcoded = False
            self._preview_sig = None
            self._preview_frames = []
            self.preview_build_progress.set_fraction(0)
            self.preview_area.queue_draw()
            self.preview_slider.set_range(0, 1)
            self.preview_slider.set_value(0)
            return
        settings = self._settings()
        self._resolve_preview(sequence, settings)
        frames = self._preview_frames
        count = len(frames)
        self._preview_index = max(0, min(self._preview_index, count - 1))
        if self._preview_is_transcoded:
            index = self._preview_index
            self.preview_label.set_label(f"Transcoded preview: frame {index + 1} of {count}")
        else:
            # slider is the OUTPUT timeline; map back through the retime curve to a source frame
            preset = settings.retime_preset if settings.retime_enabled else "linear"
            out_pos = self._preview_index / max(count - 1, 1)
            index = round(retime_source_position(preset, out_pos) * (count - 1))
            index = max(0, min(index, count - 1))
            mode = "retimed" if (settings.retime_enabled and settings.retime_preset != "linear") else "source"
            self.preview_label.set_label(f"{sequence.directory.name}: {mode} frame {index + 1} of {count}")
        try:
            self.preview_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(frames[index]))
        except (GLib.Error, IndexError):
            self.preview_pixbuf = None
        self.preview_area.queue_draw()
        self.preview_slider.set_range(0, max(count - 1, 0))
        if int(self.preview_slider.get_value()) != self._preview_index:
            self.preview_slider.set_value(self._preview_index)

    def _resolve_preview(self, sequence: Sequence, settings: RenderSettings) -> None:
        # cheap signature so scrubbing/playback skip the O(frames) freshness check each tick
        sig = (
            str(sequence.directory), sequence.first_number, sequence.digits, sequence.frame_count,
            settings.input_fps, settings.output_fps, settings.retime_enabled, settings.retime_speed, settings.retime_preset,
            settings.crop_enabled, settings.crop_x, settings.crop_y, settings.crop_width, settings.crop_height,
        )
        if self._preview_sig == sig:
            return
        self._preview_sig = sig
        spec = preview_spec(sequence, settings, self._preview_cache_root())
        if preview_ready(spec, sequence, settings) and not self._building_preview:
            self._preview_frames = preview_frames(spec)
            self._preview_is_transcoded = True
            self.preview_build_progress.set_fraction(1)
        else:
            self._preview_frames = list(sequence.frames)
            self._preview_is_transcoded = False
            if not self._building_preview:
                self.preview_build_progress.set_fraction(0)

    def _preview_cache_root(self) -> Path:
        return Path(GLib.get_user_cache_dir()) / "timelapse-maker" / "previews"

    def _build_preview(self) -> None:
        sequence = self._preview_sequence()
        if not sequence:
            self._toast("No sequence to preview.")
            return
        if self._building_preview:
            self._toast("Preview is already building.")
            return
        try:
            settings = self._settings()
            spec = preview_spec(sequence, settings, self._preview_cache_root())
        except (OSError, ValueError) as error:
            self._toast(f"Cannot build preview: {error}")
            return
        if preview_ready(spec, sequence, settings):
            self.preview_build_progress.set_fraction(1)
            self._preview_index = 0
            self._update_preview()
            self._toast("Transcoded preview already built.")
            return
        self._building_preview = True
        self.preview_build_progress.set_fraction(0)
        self.preview_label.set_label("Building transcoded preview...")
        try:
            threading.Thread(target=self._build_preview_worker, args=(sequence, settings), daemon=True).start()
        except RuntimeError as error:
            self._preview_failed(str(error))

    def _build_preview_worker(self, sequence: Sequence, settings: RenderSettings) -> None:
        try:
            spec = preview_spec(sequence, settings, self._preview_cache_root())
            build_preview(spec, sequence, settings, lambda value, total: GLib.idle_add(self._preview_build_progress, value, total))
        except Exception as error:
            GLib.idle_add(self._preview_failed, str(error))
            return
        GLib.idle_add(self._preview_ready)

    def _preview_ready(self) -> bool:
        self._building_preview = False
        self.preview_build_progress.set_fraction(1)
        self._preview_index = 0
        self._preview_sig = None
        self._update_preview()
        self._toast("Transcoded preview ready.")
        return False

    def _preview_failed(self, message: str) -> bool:
        self._building_preview = False
        self.preview_build_progress.set_fraction(0)
        self._toast(f"Preview build failed: {message}")
        self._update_preview()
        return False

    def _preview_build_progress(self, value: int, total: int | None) -> bool:
        if total:
            self.preview_build_progress.set_fraction(min(value / total, 1.0))
        return False

    def _preview_to_start(self) -> None:
        count = len(self._preview_frames)
        if not count:
            return
        self._preview_index = 0
        self._update_preview()

    def _draw_preview(self, _area: Gtk.DrawingArea, ctx: object, width: int, height: int) -> None:
        now = GLib.get_monotonic_time()
        self._draw_times.append(now)
        while self._draw_times and self._draw_times[0] < now - 1_000_000:
            self._draw_times.popleft()
        ctx.set_source_rgb(0.08, 0.08, 0.08)
        ctx.paint()
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            return
        image_width = pixbuf.get_width()
        image_height = pixbuf.get_height()
        if image_width <= 0 or image_height <= 0:
            return
        # visible region: full frame, or the crop rectangle when crop is enabled
        # (raw mode only; the transcoded preview already has crop baked in)
        ox = oy = 0
        region_w, region_h = image_width, image_height
        if not self._preview_is_transcoded:
            settings = self._settings()
            if settings.crop_enabled and settings.crop_width and settings.crop_height:
                cx, cy = max(settings.crop_x, 0), max(settings.crop_y, 0)
                cw = max(2, min(settings.crop_width, image_width - cx))
                ch = max(2, min(settings.crop_height, image_height - cy))
                if cx + cw <= image_width and cy + ch <= image_height:
                    ox, oy, region_w, region_h = cx, cy, cw, ch
        scale = min(width / region_w, height / region_h)
        draw_width = region_w * scale
        draw_height = region_h * scale
        ctx.save()
        ctx.translate((width - draw_width) / 2, (height - draw_height) / 2)
        ctx.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(ctx, pixbuf, -ox, -oy)
        ctx.rectangle(0, 0, region_w, region_h)
        ctx.fill()
        ctx.restore()
        if _settings_get_bool(self.settings_store, "show-canvas-overlay", True):
            self._draw_overlay(ctx, width, image_width, image_height, len(self._draw_times))

    def _draw_overlay(self, ctx: object, canvas_width: int, pixbuf_w: int, pixbuf_h: int, fps: int) -> None:
        text = f"{fps} fps  |  {pixbuf_w}x{pixbuf_h}"
        ctx.select_font_face("monospace")
        ctx.set_font_size(13)
        extents = ctx.text_extents(text)
        pad = 6
        box_w = extents.width + pad * 2
        box_h = extents.height + pad * 2
        x = canvas_width - box_w - 8
        y = 8
        ctx.set_source_rgba(0, 0, 0, 0.6)
        ctx.rectangle(x, y, box_w, box_h)
        ctx.fill()
        ctx.set_source_rgb(1, 1, 1)
        ctx.move_to(x + pad - extents.x_bearing, y + pad - extents.y_bearing)
        ctx.show_text(text)

    def _preview_scrubbed(self) -> None:
        value = int(self.preview_slider.get_value())
        if value != self._preview_index:
            self._preview_index = value
            self._update_preview()

    def _step_preview(self, direction: int) -> None:
        count = len(self._preview_frames)
        if not count:
            return
        self._preview_index = (self._preview_index + direction) % count
        self._update_preview()

    def _toggle_preview_playback(self) -> None:
        self._playing = self.play_button.get_active()
        self.play_button.set_icon_name("media-playback-pause-symbolic" if self._playing else "media-playback-start-symbolic")
        if self._playing:
            interval = max(1, round(1000 / max(self.output_fps.get_value(), 1)))
            GLib.timeout_add(interval, self._play_preview_tick)

    def _play_preview_tick(self) -> bool:
        if not self._playing:
            return False
        self._step_preview(1)
        return True

    def _draw_retime_graph(self, _area: Gtk.DrawingArea, ctx: object, width: int, height: int) -> None:
        ctx.set_source_rgb(0.15, 0.15, 0.15)
        ctx.paint()
        ctx.set_source_rgb(0.7, 0.7, 0.7)
        ctx.rectangle(0.5, 0.5, width - 1, height - 1)
        ctx.stroke()
        # faint reference diagonal = constant speed
        ctx.set_source_rgb(0.3, 0.3, 0.3)
        ctx.move_to(0, height)
        ctx.line_to(width, 0)
        ctx.stroke()
        # selected preset: input position (x-axis) -> output position (y-axis)
        preset_id = self.retime_preset.get_active_id() if hasattr(self, "retime_preset") else "linear"
        curve = RETIME_PRESETS.get(preset_id, RETIME_PRESETS["linear"])[1]
        ctx.set_source_rgb(0.2, 0.6, 0.9)
        ctx.set_line_width(2)
        for i in range(width + 1):
            x = i / width
            py = height - curve(x) * height
            (ctx.move_to if i == 0 else ctx.line_to)(x * width, py)
        ctx.stroke()

    def _render_finished(self, message: str = "Render queue finished.") -> bool:
        self._rendering = False
        self._cancel_requested = False
        self.runner = None
        self.render_button.set_sensitive(True)
        self._toast(message)
        return False

    def _show_preferences(self, *_: object) -> None:
        window = Gtk.Window(title="Preferences", transient_for=self, modal=True, default_width=440)
        notebook = Gtk.Notebook()
        window.set_child(notebook)

        general = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        restore = Gtk.CheckButton(label="Restore last folders on startup")
        restore.set_active(_settings_get_bool(self.settings_store, "restore-last-folders", True))
        restore.connect("toggled", lambda button: _settings_set_bool(self.settings_store, "restore-last-folders", button.get_active()))
        hardware = Gtk.CheckButton(label="Show hardware meters")
        hardware.set_active(_settings_get_bool(self.settings_store, "show-hardware-meters", True))
        hardware.connect("toggled", lambda button: _settings_set_bool(self.settings_store, "show-hardware-meters", button.get_active()))
        overlay = Gtk.CheckButton(label="Show canvas overlay (FPS + resolution)")
        overlay.set_active(_settings_get_bool(self.settings_store, "show-canvas-overlay", True))
        overlay.connect("toggled", lambda button: (_settings_set_bool(self.settings_store, "show-canvas-overlay", button.get_active()), self.preview_area.queue_draw()))
        for widget in (restore, hardware, overlay):
            general.append(widget)
        notebook.append_page(general, Gtk.Label(label="General"))

        window.present()

    def _choose_folder(self, entry: Gtk.Entry) -> None:
        dialog = Gtk.FileDialog(title="Choose folder")
        dialog.select_folder(self, None, lambda dialog, result: self._folder_chosen(dialog, result, entry))

    def _folder_chosen(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, entry: Gtk.Entry) -> None:
        try:
            folder = dialog.select_folder_finish(result)
            if folder and folder.get_path():
                entry.set_text(folder.get_path())
                if self.settings_store:
                    key = "last-input-folder" if entry is self.input_entry else "last-output-folder"
                    self.settings_store.set_string(key, folder.get_path())
        except GLib.Error:
            pass

    def _show_about(self, *_: object) -> None:
        dialog = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=VERSION, developer_name="reelmesh")
        dialog.present(self)

    def _update_monitoring(self) -> bool:
        mem_value = get_memory_usage()
        show_hardware = _settings_get_bool(self.settings_store, "show-hardware-meters", True)
        if show_hardware and not self._gpu_probe_active:
            self._gpu_probe_active = True
            try:
                threading.Thread(target=self._probe_gpu, daemon=True).start()
            except RuntimeError:
                self._gpu_probe_active = False
        gpu_name, gpu_value = (self._gpu_name, self._gpu_value) if show_hardware else (None, None)
        cpu_value = get_cpu_usage()
        self._peak_cpu = _peak(self._peak_cpu, cpu_value)
        self._peak_mem = _peak(self._peak_mem, mem_value)
        self._peak_gpu = _peak(self._peak_gpu, gpu_value)
        peak = f" peaks CPU {_fmt(self._peak_cpu)}, Memory {_fmt(self._peak_mem)}, GPU {_fmt(self._peak_gpu)}" if self._rendering else ""
        self.monitor_label.set_label(f"CPU {_fmt(cpu_value)}, Memory {_fmt(mem_value)}, GPU {gpu_name or '-'} {_fmt(gpu_value)}{peak}")
        return True

    def _probe_gpu(self) -> None:
        name, value = get_gpu_usage()
        GLib.idle_add(self._gpu_probe_finished, name, value)

    def _gpu_probe_finished(self, name: str | None, value: float | None) -> bool:
        self._gpu_name = name
        self._gpu_value = value
        self._gpu_probe_active = False
        return False

    def _progress(self, value: int, total: int | None) -> bool:
        if total:
            self.progress.set_fraction(min(value / total, 1.0))
        return False

    def _append_log(self, message: str) -> bool:
        buffer = self.log.get_buffer()
        buffer.insert(buffer.get_end_iter(), f"{message}\n")
        return False

    def _toast(self, message: str) -> bool:
        self.toast_overlay.add_toast(Adw.Toast(title=message))
        return False


def _entry(placeholder: str) -> Gtk.Entry:
    entry = Gtk.Entry()
    entry.set_placeholder_text(placeholder)
    return entry


def _fmt(value: float | None) -> str:
    return "-" if value is None else f"{value:.0f}%"


def _peak(current: float | None, value: float | None) -> float | None:
    if value is None:
        return current
    return value if current is None else max(current, value)


def _optional_int(value: str) -> int | None:
    value = value.strip()
    return int(value) if value.isdecimal() else None


def _settings_store() -> Gio.Settings | None:
    try:
        source = Gio.SettingsSchemaSource.get_default()
        if not source or not source.lookup(APP_ID, True):
            return None
        return Gio.Settings.new(APP_ID)
    except Exception:
        return None


def _settings_get_bool(settings: Gio.Settings | None, key: str, default: bool) -> bool:
    try:
        return settings.get_boolean(key) if settings else default
    except Exception:
        return default


def _settings_set_bool(settings: Gio.Settings | None, key: str, value: bool) -> None:
    try:
        if settings:
            settings.set_boolean(key, value)
    except Exception:
        pass


def _settings_get_string(settings: Gio.Settings | None, key: str) -> str:
    try:
        return settings.get_string(key) if settings else ""
    except Exception:
        return ""


def main() -> int:
    app = TimelapseMaker()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
