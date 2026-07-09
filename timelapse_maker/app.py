from __future__ import annotations

from pathlib import Path
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Adw, Gdk, GdkPixbuf, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, VERSION
from .engine import CODECS, RenderSettings, Sequence, ffmpeg_command, scan_tree
from .monitoring import get_cpu_usage, get_gpu_usage, get_memory_usage
from .presets import import_legacy_presets, list_presets, load_preset, save_preset
from .project import Project, ProjectHistory, SequenceRef, load_project, relink_path, save_project
from .proxy import build_proxy, proxy_ready, proxy_spec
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
        self._building_proxy = False
        self._peak_cpu: float | None = None
        self._peak_mem: float | None = None
        self._peak_gpu: float | None = None
        self.settings_store = _settings_store()
        self._build_actions()
        self._build_ui()
        initial_project = self._project_from_ui()
        self.history = ProjectHistory(initial_project)
        self.saved_project = initial_project
        self._refresh_document_state()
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
        build_preview.connect("clicked", lambda *_: self._build_proxy_preview())

        for widget in (self.input_entry, browse_input, self.output_entry, browse_output, scan, build_preview):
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
        for widget in (self.input_entry, self.output_entry, self.custom_width, self.custom_height, self.basename_entry):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.crop_width, self.crop_height):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.codec_combo, self.scale_combo):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.input_fps, self.output_fps, self.crf, self.crop_x, self.crop_y, self.retime_speed):
            widget.connect("value-changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.crop_enabled, self.retime_enabled):
            widget.connect("toggled", lambda *_: self._commit_project_from_ui())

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
        load.connect("clicked", lambda *_: self._load_first_preset())
        preset_box.append(self.preset_entry)
        preset_box.append(save)
        preset_box.append(load)
        left.append(preset_box)

        start = Gtk.Button(label="Render Selected")
        start.add_css_class("suggested-action")
        start.connect("clicked", lambda *_: self._render_selected())
        cancel = Gtk.Button(label="Cancel")
        cancel.set_action_name("win.cancel")
        left.append(start)
        left.append(cancel)

        self.monitor_label = Gtk.Label(label="CPU -, Memory -, GPU -", xalign=0)
        left.append(self.monitor_label)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        content.set_end_child(right)
        self.preview_area = Gtk.DrawingArea(hexpand=True, vexpand=True)
        self.preview_area.set_size_request(480, 270)
        self.preview_area.set_draw_func(self._draw_preview)
        self.preview_video = Gtk.Video(hexpand=True, vexpand=True)
        self.preview_video.set_size_request(480, 270)
        self.preview_video.set_loop(True)
        self.preview_stack = Gtk.Stack(hexpand=True, vexpand=True)
        self.preview_stack.add_named(self.preview_area, "frames")
        self.preview_stack.add_named(self.preview_video, "proxy")
        self.preview_stack.set_visible_child_name("frames")
        self.preview_label = Gtk.Label(label="Preview appears after scan", xalign=0)
        self.preview_slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.preview_slider.set_draw_value(False)
        self.preview_slider.connect("value-changed", lambda *_: self._preview_scrubbed())
        preview_controls = Gtk.Box(spacing=6)
        previous = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous frame")
        previous.connect("clicked", lambda *_: self._step_preview(-1))
        self.play_button = Gtk.ToggleButton(icon_name="media-playback-start-symbolic", tooltip_text="Play preview")
        self.play_button.connect("toggled", lambda *_: self._toggle_preview_playback())
        next_button = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next frame")
        next_button.connect("clicked", lambda *_: self._step_preview(1))
        for widget in (previous, self.play_button, next_button):
            preview_controls.append(widget)
        self.retime_graph = Gtk.DrawingArea(height_request=80)
        self.retime_graph.set_draw_func(self._draw_retime_graph)
        right.append(self.preview_stack)
        right.append(self.preview_label)
        right.append(self.preview_slider)
        right.append(preview_controls)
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
            retime_enabled=self.retime_enabled.get_active(),
            retime_points=((0.0, 1.0), (0.5, self.retime_speed.get_value()), (1.0, 1.0)),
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
        self.input_entry.set_text(project.input_folder)
        self.output_entry.set_text(project.output_folder)
        self.codec_combo.set_active_id(project.settings.codec_id)
        self.scale_combo.set_active_id(project.settings.scale)
        self.input_fps.set_value(project.settings.input_fps)
        self.output_fps.set_value(project.settings.output_fps)
        self.crf.set_value(project.settings.crf)
        self.custom_width.set_text("" if project.settings.custom_width is None else str(project.settings.custom_width))
        self.custom_height.set_text("" if project.settings.custom_height is None else str(project.settings.custom_height))
        self.basename_entry.set_text(project.settings.output_basename)
        self.crop_enabled.set_active(project.settings.crop_enabled)
        self.crop_x.set_value(project.settings.crop_x)
        self.crop_y.set_value(project.settings.crop_y)
        self.crop_width.set_text("" if project.settings.crop_width is None else str(project.settings.crop_width))
        self.crop_height.set_text("" if project.settings.crop_height is None else str(project.settings.crop_height))
        self.retime_enabled.set_active(project.retime_enabled)
        self.retime_speed.set_value(project.retime_points[1][1] if len(project.retime_points) > 2 else 1)
        self._sync_sequence_selection(project)
        self._applying_project = False
        self._refresh_control_sensitivity()
        self.retime_graph.queue_draw()
        self._refresh_document_state()

    def _clear_sequences(self) -> None:
        self.sequences.clear()
        self.checks.clear()
        self._preview_index = 0
        self.preview_video.set_file(None)
        self.preview_stack.set_visible_child_name("frames")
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
        selected = [sequence for sequence, check in zip(self.sequences, self.checks) if check.get_active()]
        output_dir = Path(self.output_entry.get_text()).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        if not selected:
            self._toast("No sequences selected.")
            return
        self._rendering = True
        self._peak_cpu = self._peak_mem = self._peak_gpu = None
        threading.Thread(target=self._render_worker, args=(selected, output_dir, self._settings()), daemon=True).start()

    def _render_worker(self, selected: list[Sequence], output_dir: Path, settings: RenderSettings) -> None:
        self.runner = FFmpegRunner()
        for index, sequence in enumerate(selected, start=1):
            command, destination = ffmpeg_command(sequence, output_dir, settings)
            GLib.idle_add(self._append_log, f"Rendering {destination.name}")
            code = self.runner.run(command, sequence.frame_count, lambda frame, total: GLib.idle_add(self._progress, frame, total), lambda msg: GLib.idle_add(self._append_log, msg))
            if code != 0:
                GLib.idle_add(self._toast, f"FFmpeg failed for {destination.name}.")
                break
            GLib.idle_add(self._progress, index, len(selected))
        GLib.idle_add(self._render_finished)
        GLib.idle_add(self._toast, "Render queue finished.")

    def _cancel(self) -> None:
        if self.runner:
            self.runner.cancel()
            self._rendering = False
            self._toast("Cancellation requested.")

    def _save_preset(self) -> None:
        path = save_preset(self.preset_entry.get_text() or "Default", self._settings())
        self._toast(f"Saved {path.name}.")

    def _load_first_preset(self) -> None:
        presets = list_presets()
        if not presets:
            self._toast("No presets found.")
            return
        settings = load_preset(presets[0])
        self.codec_combo.set_active_id(settings.codec_id)
        self.scale_combo.set_active_id(settings.scale)
        self.input_fps.set_value(settings.input_fps)
        self.output_fps.set_value(settings.output_fps)
        self.crf.set_value(settings.crf)
        self.basename_entry.set_text(settings.output_basename)
        self._toast(f"Loaded {presets[0].name}.")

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
            self.project_path = Path(file.get_path())
            project = load_project(self.project_path)
            self.history = ProjectHistory(project)
            self.saved_project = project
            self._clear_sequences()
            self._apply_project(project)
            missing = project.missing_paths()
            if missing:
                self._show_missing_paths(missing)
            else:
                self._toast(f"Opened {self.project_path.name}.")
        except (GLib.Error, OSError, ValueError) as error:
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
            save_project(project, self.project_path)
            self.saved_project = project
            self._refresh_document_state()
            self._toast(f"Saved {self.project_path.name}.")
            return
        dialog = Gtk.FileDialog(title="Save project")
        dialog.set_initial_name("timelapse.tlmaker")
        dialog.save(self, None, self._project_saved)

    def _project_saved(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.save_finish(result)
            if file and file.get_path():
                self.project_path = Path(file.get_path())
                project = self._project_from_ui()
                save_project(project, self.project_path)
                self.saved_project = project
                self._refresh_document_state()
                self._toast(f"Saved {self.project_path.name}.")
        except (GLib.Error, OSError) as error:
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
        if hasattr(self, "retime_graph"):
            self.retime_graph.set_sensitive(self.retime_enabled.get_active())

    def _sequence_toggled(self) -> None:
        self._commit_project_from_ui()
        self._preview_index = 0
        self.preview_video.set_file(None)
        self.preview_stack.set_visible_child_name("frames")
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
            self.preview_area.queue_draw()
            self.preview_slider.set_range(0, 1)
            self.preview_slider.set_value(0)
            return
        self._preview_index = max(0, min(self._preview_index, sequence.frame_count - 1))
        frame = sequence.frames[self._preview_index]
        try:
            self.preview_pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(frame))
        except GLib.Error:
            self.preview_pixbuf = None
        self.preview_label.set_label(f"{sequence.directory.name}: frame {self._preview_index + 1} of {sequence.frame_count}")
        self.preview_area.queue_draw()
        self.preview_slider.set_range(0, max(sequence.frame_count - 1, 0))
        if int(self.preview_slider.get_value()) != self._preview_index:
            self.preview_slider.set_value(self._preview_index)

    def _proxy_cache_root(self) -> Path:
        return Path(GLib.get_user_cache_dir()) / "timelapse-maker" / "proxies"

    def _build_proxy_preview(self) -> None:
        sequence = self._preview_sequence()
        if not sequence:
            self._toast("No sequence to preview.")
            return
        if self._building_proxy:
            self._toast("Preview is already building.")
            return
        fps = self.input_fps.get_value()
        spec = proxy_spec(sequence, self._proxy_cache_root(), fps)
        if proxy_ready(spec, sequence, fps):
            self._show_proxy(spec.video_path)
            return
        self._building_proxy = True
        self.preview_label.set_label("Building proxy preview...")
        threading.Thread(target=self._build_proxy_worker, args=(sequence, fps), daemon=True).start()

    def _build_proxy_worker(self, sequence: Sequence, fps: float) -> None:
        spec = proxy_spec(sequence, self._proxy_cache_root(), fps)
        try:
            build_proxy(spec, sequence, fps)
        except (OSError, subprocess.CalledProcessError) as error:
            GLib.idle_add(self._proxy_failed, str(error))
            return
        GLib.idle_add(self._proxy_ready, str(spec.video_path))

    def _proxy_ready(self, path: str) -> bool:
        self._building_proxy = False
        self._show_proxy(Path(path))
        return False

    def _proxy_failed(self, message: str) -> bool:
        self._building_proxy = False
        self._toast(f"Preview build failed: {message}")
        self._update_preview()
        return False

    def _show_proxy(self, path: Path) -> None:
        self.preview_video.set_file(Gio.File.new_for_path(str(path)))
        self.preview_stack.set_visible_child_name("proxy")
        self.preview_label.set_label(f"Proxy preview: {path.name}")

    def _draw_preview(self, _area: Gtk.DrawingArea, ctx: object, width: int, height: int) -> None:
        ctx.set_source_rgb(0.08, 0.08, 0.08)
        ctx.paint()
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            return
        image_width = pixbuf.get_width()
        image_height = pixbuf.get_height()
        if image_width <= 0 or image_height <= 0:
            return
        scale = min(width / image_width, height / image_height)
        draw_width = image_width * scale
        draw_height = image_height * scale
        ctx.save()
        ctx.translate((width - draw_width) / 2, (height - draw_height) / 2)
        ctx.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(ctx, pixbuf, 0, 0)
        ctx.rectangle(0, 0, image_width, image_height)
        ctx.fill()
        ctx.restore()

    def _preview_scrubbed(self) -> None:
        value = int(self.preview_slider.get_value())
        if value != self._preview_index:
            self._preview_index = value
            self._update_preview()

    def _step_preview(self, direction: int) -> None:
        sequence = self._preview_sequence()
        if not sequence:
            return
        self._preview_index = (self._preview_index + direction) % sequence.frame_count
        self._update_preview()

    def _toggle_preview_playback(self) -> None:
        self._playing = self.play_button.get_active()
        self.play_button.set_icon_name("media-playback-pause-symbolic" if self._playing else "media-playback-start-symbolic")
        if self._playing:
            GLib.timeout_add(200, self._play_preview_tick)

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
        speed = self.retime_speed.get_value() if hasattr(self, "retime_speed") else 1
        mid_y = height - min(speed / 4, 1) * height
        ctx.set_source_rgb(0.2, 0.6, 0.9)
        ctx.set_line_width(2)
        ctx.move_to(0, height / 2)
        ctx.line_to(width / 2, mid_y)
        ctx.line_to(width, height / 2)
        ctx.stroke()

    def _render_finished(self) -> bool:
        self._rendering = False
        return False

    def _show_preferences(self, *_: object) -> None:
        window = Gtk.Window(title="Preferences", transient_for=self, modal=True, default_width=360)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        window.set_child(box)
        restore = Gtk.CheckButton(label="Restore last folders on startup")
        restore.set_active(_settings_get_bool(self.settings_store, "restore-last-folders", True))
        restore.connect("toggled", lambda button: _settings_set_bool(self.settings_store, "restore-last-folders", button.get_active()))
        hardware = Gtk.CheckButton(label="Show hardware meters")
        hardware.set_active(_settings_get_bool(self.settings_store, "show-hardware-meters", True))
        hardware.connect("toggled", lambda button: _settings_set_bool(self.settings_store, "show-hardware-meters", button.get_active()))
        for widget in (restore, hardware):
            box.append(widget)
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
        gpu_name, gpu_value = get_gpu_usage() if _settings_get_bool(self.settings_store, "show-hardware-meters", True) else (None, None)
        cpu_value = get_cpu_usage()
        self._peak_cpu = _peak(self._peak_cpu, cpu_value)
        self._peak_mem = _peak(self._peak_mem, mem_value)
        self._peak_gpu = _peak(self._peak_gpu, gpu_value)
        peak = f" peaks CPU {_fmt(self._peak_cpu)}, Memory {_fmt(self._peak_mem)}, GPU {_fmt(self._peak_gpu)}" if self._rendering else ""
        self.monitor_label.set_label(f"CPU {_fmt(cpu_value)}, Memory {_fmt(mem_value)}, GPU {gpu_name or '-'} {_fmt(gpu_value)}{peak}")
        return True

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
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
