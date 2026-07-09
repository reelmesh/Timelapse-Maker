from __future__ import annotations

from pathlib import Path
import threading

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

from . import APP_ID, APP_NAME, VERSION
from .engine import CODECS, RenderSettings, Sequence, ffmpeg_command, scan_tree
from .monitoring import get_cpu_usage, get_gpu_usage, get_memory_usage
from .presets import import_legacy_presets, list_presets, load_preset, save_preset
from .runner import FFmpegRunner


class TimelapseMaker(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.connect("activate", self._activate)

    def _activate(self, app: Adw.Application) -> None:
        import_legacy_presets()
        window = MainWindow(app)
        window.present()


class MainWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application) -> None:
        super().__init__(application=app, title=APP_NAME, default_width=1180, default_height=760)
        self.sequences: list[Sequence] = []
        self.checks: list[Gtk.CheckButton] = []
        self.runner: FFmpegRunner | None = None
        self._build_actions()
        self._build_ui()
        GLib.timeout_add_seconds(1, self._update_monitoring)

    def _build_actions(self) -> None:
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", self._show_about)
        self.add_action(about)

        cancel = Gio.SimpleAction.new("cancel", None)
        cancel.connect("activate", lambda *_: self._cancel())
        self.add_action(cancel)

    def _build_ui(self) -> None:
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        header.set_title_widget(Adw.WindowTitle(title=APP_NAME, subtitle="Image sequences to video"))
        about_button = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About")
        about_button.set_action_name("win.about")
        header.pack_end(about_button)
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
        content.set_start_child(left)

        self.input_entry = _entry("Image folder")
        self.output_entry = _entry("Output folder")
        browse_input = Gtk.Button(label="Choose Input")
        browse_input.connect("clicked", lambda *_: self._choose_folder(self.input_entry))
        browse_output = Gtk.Button(label="Choose Output")
        browse_output.connect("clicked", lambda *_: self._choose_folder(self.output_entry))
        scan = Gtk.Button(label="Scan")
        scan.add_css_class("suggested-action")
        scan.connect("clicked", lambda *_: self._scan())

        for widget in (self.input_entry, browse_input, self.output_entry, browse_output, scan):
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
        self.custom_width = Gtk.SpinButton.new_with_range(2, 16384, 2)
        self.custom_width.set_value(1920)
        self.custom_height = Gtk.SpinButton.new_with_range(2, 16384, 2)
        self.custom_height.set_value(1080)
        self.basename_entry = _entry("Optional output base name")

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
            ]
        ):
            grid.attach(Gtk.Label(label=label, xalign=0), 0, row, 1, 1)
            grid.attach(widget, 1, row, 1, 1)
        left.append(grid)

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
        self.sequence_list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, vexpand=True)
        scroll = Gtk.ScrolledWindow(child=self.sequence_list, vexpand=True)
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
            custom_width=self.custom_width.get_value_as_int(),
            custom_height=self.custom_height.get_value_as_int(),
            output_basename=self.basename_entry.get_text(),
        )

    def _scan(self) -> None:
        self.sequences = scan_tree(self.input_entry.get_text())
        self.checks.clear()
        while child := self.sequence_list.get_first_child():
            self.sequence_list.remove(child)
        for sequence in self.sequences:
            check = Gtk.CheckButton(label=f"{sequence.directory.name}: {sequence.prefix}{sequence.first_number:0{sequence.digits}d}{sequence.suffix} ({sequence.frame_count} frames)")
            check.set_active(True)
            self.checks.append(check)
            self.sequence_list.append(check)
        self._toast(f"Found {len(self.sequences)} sequence(s).")

    def _render_selected(self) -> None:
        selected = [sequence for sequence, check in zip(self.sequences, self.checks) if check.get_active()]
        output_dir = Path(self.output_entry.get_text()).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        if not selected:
            self._toast("No sequences selected.")
            return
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
        GLib.idle_add(self._toast, "Render queue finished.")

    def _cancel(self) -> None:
        if self.runner:
            self.runner.cancel()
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

    def _choose_folder(self, entry: Gtk.Entry) -> None:
        dialog = Gtk.FileDialog(title="Choose folder")
        dialog.select_folder(self, None, lambda dialog, result: self._folder_chosen(dialog, result, entry))

    def _folder_chosen(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, entry: Gtk.Entry) -> None:
        try:
            folder = dialog.select_folder_finish(result)
            if folder and folder.get_path():
                entry.set_text(folder.get_path())
        except GLib.Error:
            pass

    def _show_about(self, *_: object) -> None:
        dialog = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=VERSION, developer_name="reelmesh")
        dialog.present(self)

    def _update_monitoring(self) -> bool:
        cpu = _fmt(get_cpu_usage())
        mem = _fmt(get_memory_usage())
        gpu_name, gpu = get_gpu_usage()
        self.monitor_label.set_label(f"CPU {cpu}, Memory {mem}, GPU {gpu_name or '-'} {_fmt(gpu)}")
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


def main() -> int:
    app = TimelapseMaker()
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())

