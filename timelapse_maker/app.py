from __future__ import annotations

from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path
import threading
import re
import tempfile
import sys

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk

if sys.platform.startswith("linux"):
    Gdk.set_allowed_backends("wayland")

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Adw, GdkPixbuf, Gio, GLib, GObject, Graphene, Gtk

from . import APP_ID, APP_NAME, VERSION
from .engine import CODECS, RETIME_PRESETS, RenderSettings, Sequence, TimingMap, ffmpeg_command, find_sequences, retime_source_position, scan_tree, trimmed_sequence
from .framing import Rect, drag_rect, fit_image, hit_test
from .monitoring import get_cpu_usage, get_gpu_usage, get_memory_usage
from .native import native_command, still_preview_command
from .playback import DECODE_LOCK, prepare_playback
from .presets import (EXPORT_BUILTINS, apply_export_preset, export_values, find_preset, import_legacy_presets,
                      list_presets, load_preset, remove_export_preset, restore_export_preset, save_export_preset)
from .project import Crop, Timing, Project, ProjectHistory, SequenceRef, load_project, relink_path, save_project
from .runner import FFmpegRunner, playback_runner
from .timing_ui import TrimEditor
from .retime_ui import RetimeEditor
from .deflicker_ui import DeflickerEditor
from .export_ui import Choice, PlannedFiles, FORMATS, CODEC_NAMES, PROFILES
from .combined import render_combined, combined_path
from .deflicker import ExposureSession, with_exposure
from .engine import validate_deflicker


class _PreviewArea(Gtk.Widget):
    def __init__(self, snapshot_func, **kwargs):
        super().__init__(**kwargs)
        self._snapshot_func = snapshot_func

    def do_snapshot(self, snapshot):
        self._snapshot_func(self, snapshot, self.get_width(), self.get_height())


class _ThumbnailArea(Gtk.DrawingArea):
    def do_get_request_mode(self):
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, orientation, for_size):
        size = 220 if orientation == Gtk.Orientation.HORIZONTAL else round((for_size if for_size > 0 else 220) * 9 / 16)
        return size, size, -1, -1


class _CatalogItem(GObject.Object):
    def __init__(self, sequence: Sequence) -> None:
        super().__init__()
        self.sequence = sequence
        self.ref = SequenceRef.of(sequence)


@dataclass(frozen=True)
class _ScanRequest:
    kind: str
    root: str = ""
    project: Project | None = None
    path: Path | None = None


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
        super().__init__(application=app, title=APP_NAME, default_width=1440, default_height=960)
        Adw.StyleManager.get_default().set_color_scheme(Adw.ColorScheme.PREFER_DARK)
        self.sequences: list[Sequence] = []
        self._scanned_root = ""
        self._scan_generation = 0
        self._scan_pending = None
        self._scan_active = None
        self._scan_busy = False
        self._saving = False
        self.active_ref: SequenceRef | None = None
        self._drag = None
        self._preview_path = None
        self._sequence_indices = {}
        self._catalog = Gio.ListStore.new(_CatalogItem)
        self.export_selection = Gtk.MultiSelection.new(self._catalog)
        self.export_selection.connect("selection-changed", self._export_selection_changed)
        self.sequence_selection = Gtk.SingleSelection(model=self._catalog, autoselect=False, can_unselect=True)
        self.sequence_selection.connect("notify::selected", self._grid_selected)
        self._bound_cards = set()
        self.runner: FFmpegRunner | None = None
        self.project_path: Path | None = None
        self.history = ProjectHistory()
        self.saved_project = self.history.current
        self._missing_paths: list[str] = []
        self._applying_project = False
        self._preview_index = 0
        self._preview_timing = None
        self._trim_start, self._trim_end, self._hold_seconds = 0, None, 0.0
        self._retime_nodes = ()
        self._deflicker_enabled, self._deflicker_strength, self._deflicker_window, self._deflicker_region = False, .7, 25, None
        self.preview_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._preview_texture = self._texture_pixbuf = None
        self._framing_overlay = self._framing_overlay_key = None
        self._preview_size: tuple[int, int] | None = None
        self._preview_file_bytes = None
        self._still_generation = 0
        self._still_pending = None
        self._still_runner = None
        self._still_error = None
        self._image_executor = None
        self._thumbnail_generation = 0
        self._thumbnail_cache = OrderedDict()
        self._thumbnail_pending = OrderedDict()
        self._thumbnail_active = None
        self._thumbnail_areas = set()
        self._strip_ref = None
        self._playing = False
        self._play_source = None
        self._play_next = 0
        self._playback_cache = None
        self._play_ready = self._play_requested_index = None
        self._play_wait_label = None
        self._playback_pending = None
        self._playback_building = False
        self._playback_generation = 0
        self._rendering = False
        self._closed = False
        self._pending_export = None
        self._playback_closing = 0
        self._cancel_requested = False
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
        self.connect("unrealize", lambda *_: self._stop_background_work())
        GLib.timeout_add_seconds(1, self._update_monitoring)

    def _build_actions(self) -> None:
        for name, callback in {
            "new-project": self._new_project,
            "open-project": self._open_project,
            "save-project": self._save_project_file,
            "save-as": self._save_as,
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
        header = Adw.HeaderBar(css_classes=["workspace-header"])
        self.window_title = Adw.WindowTitle(title=APP_NAME, subtitle="Untitled project")
        brand = Gtk.Box(spacing=12)
        icon = Gtk.Image.new_from_icon_name(APP_ID)
        mark = Path(__file__).with_name("timelapse-maker-mark.svg")
        if not mark.is_file():
            mark = Path(__file__).resolve().parent.parent / "data/branding/timelapse-maker-mark.svg"
        if mark.is_file():
            icon.set_from_file(str(mark))
        icon.set_pixel_size(32)
        brand.append(icon)
        brand.append(self.window_title)
        header.pack_start(brand)
        navigation = Gtk.Box(spacing=2, css_classes=["workflow-tabs"])
        style = Gtk.CssProvider()
        style.load_from_path(str(Path(__file__).with_name("workspace.css")))
        Gtk.StyleContext.add_provider_for_display(self.get_display(), style, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        self.tabs = {}
        for name in ("Import", "Sequences", "Framing", "Timing", "Export"):
            tab = Gtk.ToggleButton(label=name)
            if self.tabs:
                tab.set_group(self.tabs["Import"])
            tab.connect("toggled", lambda button, page=name: self._show_page(page) if button.get_active() else None)
            self.tabs[name] = tab
            if name == "Export":
                tab.add_css_class("suggested-action")
                header.pack_end(tab)
            else:
                navigation.append(tab)
        header.set_title_widget(navigation)
        header.set_centering_policy(Adw.CenteringPolicy.STRICT)
        for icon_name, action, tip in (
            ("preferences", "win.preferences", "Preferences"),
            ("save", "win.save-project", "Save project"),
        ):
            symbol = Gtk.Image.new_from_file(str(Path(__file__).with_name("icons") / f"{icon_name}.svg"))
            symbol.set_pixel_size(20)
            button = Gtk.Button(child=symbol, action_name=action, tooltip_text=tip)
            header.pack_end(button)
        menu = Gio.Menu()
        for label, action in (("New project", "new-project"), ("Open…", "open-project"), ("Save", "save-project"),
                              ("Save As…", "save-as"), ("Undo", "undo"), ("Redo", "redo"), ("About", "about")):
            menu.append(label, "win." + action)
        project_icon = Gtk.Image.new_from_file(str(Path(__file__).with_name("icons") / "project.svg"))
        project_icon.set_pixel_size(20)
        header.pack_end(Gtk.MenuButton(child=project_icon, menu_model=menu, tooltip_text="Project menu"))
        toolbar.add_top_bar(header)
        self.toast_overlay = Adw.ToastOverlay()
        toolbar.set_content(self.toast_overlay)
        self.set_content(toolbar)
        self.workspace = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self.toast_overlay.set_child(self.workspace)
        self.import_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.import_page.add_css_class("workspace-page")
        self.workspace.add_named(self.import_page, "Import")
        self.sequences_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.sequences_page.add_css_class("workspace-page")
        self.workspace.add_named(self.sequences_page, "Sequences")
        self.sequences_page.append(Gtk.Label(label="Sequences", xalign=0, css_classes=["page-title"]))
        self.sequences_page.append(Gtk.Label(label="Select a thumbnail to inspect it. Check the sequences you want to export.",
                                             xalign=0, css_classes=["dim-label"]))
        sequence_output = Gtk.Box(spacing=12)
        sequence_output.append(Gtk.Label(label="Output"))
        self.sequence_mode = Choice({'separate': 'One file per sequence', 'combined': 'One combined file'})
        self.sequence_mode.set_hexpand(False)
        self.sequence_mode.set_active_id('separate')
        self.sequence_mode.connect('changed', self._sequence_mode_changed)
        sequence_output.append(self.sequence_mode)
        self.order_button = Gtk.MenuButton(tooltip_text="Order the checked sequences for export")
        order_face = Gtk.Box(spacing=12)
        order_face.append(Gtk.Label(label="Sequence order…"))
        order_face.append(Gtk.Image(icon_name='view-list-symbolic'))
        self.order_button.set_child(order_face)
        self.order_model = Gio.ListStore.new(_CatalogItem)
        order_factory = Gtk.SignalListItemFactory()
        order_factory.connect('setup', self._setup_order_row)
        order_factory.connect('bind', self._bind_order_row)
        order_view = Gtk.ListView(model=Gtk.NoSelection.new(self.order_model), factory=order_factory)
        self.order_button.set_popover(Gtk.Popover(child=Gtk.ScrolledWindow(child=order_view,
            width_request=440, max_content_height=320, propagate_natural_height=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER)))
        self.order_button.get_popover().connect('notify::visible',lambda p,_:self._refresh_sequence_order() if p.get_visible() else None)
        sequence_output.append(self.order_button)
        sequence_output.append(Gtk.Label(label="Per-sequence edits are kept in both modes", xalign=0, wrap=True,
                                        hexpand=True, css_classes=['dim-label']))
        self.sequences_page.append(sequence_output)
        self.sequence_body = Gtk.Box(spacing=28, vexpand=True)
        self.sequences_page.append(self.sequence_body)
        sequences_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, hexpand=True)
        sequences_page.set_size_request(580, -1)
        self.sequence_body.append(sequences_page)
        self.sequence_body.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.sequence_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        self.sequence_body.append(self.sequence_view)
        self.sequence_name = Gtk.Label(xalign=0, css_classes=["section-title"])
        self.sequence_range = Gtk.Label(xalign=0, css_classes=["dim-label", "monospace"])
        self.sequence_view.append(self.sequence_name)
        self.sequence_view.append(self.sequence_range)
        self.framing_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.framing_page.add_css_class("workspace-page")
        self.workspace.add_named(self.framing_page, "Framing")
        self.framing_page.append(Gtk.Label(label="Framing", css_classes=["page-title"]))
        framing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.CENTER)
        timing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=24, css_classes=["workspace-page"])
        self.workspace.add_named(timing, "Timing")
        self.timing_view = timing
        export = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True, css_classes=["workspace-page", "delivery-page"])
        self.workspace.add_named(Gtk.ScrolledWindow(child=export), "Export")

        self.input_entry = _entry("Image folder")
        self.output_entry = _entry("Output folder")
        if _settings_get_bool(self.settings_store, "restore-last-folders", True):
            self.input_entry.set_text(_settings_get_string(self.settings_store, "last-input-folder"))
            self.output_entry.set_text(_settings_get_string(self.settings_store, "last-output-folder"))
        browse_input = Gtk.Button(label="Choose folder…")
        browse_input.connect("clicked", lambda *_: self._choose_folder(self.input_entry))
        browse_output = Gtk.Button(label="Choose Output")
        browse_output.connect("clicked", lambda *_: self._choose_folder(self.output_entry))

        self.import_page.append(Gtk.Label(label="Import images", xalign=0, css_classes=["page-title"]))
        self.folder_card = Gtk.Box(spacing=18, css_classes=["folder-card"], visible=False)
        self.folder_card.append(Gtk.Image(icon_name="folder-symbolic", pixel_size=30, css_classes=["lime"]))
        folder_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
        self.folder_title = Gtk.Label(xalign=0, css_classes=["section-title"])
        self.folder_summary = Gtk.Label(xalign=0, css_classes=["dim-label"])
        folder_text.append(self.folder_title)
        folder_text.append(self.folder_summary)
        self.folder_card.append(folder_text)
        browse_input.set_label("Change folder")
        browse_input.set_valign(Gtk.Align.CENTER)
        self.folder_card.append(browse_input)
        self.import_page.append(self.folder_card)
        self.sample_heading = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, visible=False)
        self.sample_heading.append(Gtk.Label(label="Sample frames", xalign=0, css_classes=["section-title"]))
        self.sample_heading.append(Gtk.Label(label="One frame from each sequence", xalign=0, css_classes=["dim-label"]))
        self.import_page.append(self.sample_heading)
        self.import_state = Gtk.Stack(vexpand=True, vhomogeneous=False, hhomogeneous=False)
        self.import_page.append(self.import_state)
        empty_wrap = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22, margin_start=140, margin_end=140,
                             margin_top=48, margin_bottom=150)
        empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28, vexpand=True, css_classes=["drop-zone"])
        empty.append(Gtk.Box(vexpand=True))
        empty.append(Gtk.Image(icon_name="folder-symbolic", pixel_size=56, css_classes=["lime"]))
        empty.append(Gtk.Label(label="Drop your image folder here", css_classes=["page-title"]))
        empty.append(Gtk.Label(label="Choose the folder that contains your numbered photographs.", css_classes=["dim-label"]))
        choose = Gtk.Button(label="Choose image folder", halign=Gtk.Align.CENTER, css_classes=["suggested-action"])
        choose.connect("clicked", lambda *_: self._choose_folder(self.input_entry))
        empty.append(choose)
        empty.append(Gtk.Box(vexpand=True))
        empty_wrap.append(empty)
        empty_wrap.append(Gtk.Button(label="Open an existing project…", halign=Gtk.Align.CENTER,
                                     action_name="win.open-project", css_classes=["flat", "lime"]))
        self.import_state.add_named(empty_wrap, "empty")
        self.samples = Gtk.GridView(model=Gtk.NoSelection.new(self._catalog), factory=self._card_factory(False),
                                    min_columns=1, max_columns=5, single_click_activate=True, css_classes=["sample-grid"])
        self.samples.connect("activate", lambda _view, index: self._inspect_sample(index))
        sample_scroll = Gtk.ScrolledWindow(child=self.samples, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sample_scroll.get_vadjustment().connect("value-changed", self._redraw_visible_thumbnails)
        self.import_state.add_named(sample_scroll, "samples")
        drop = Gtk.DropTarget.new(Gio.File, Gdk.DragAction.COPY)
        drop.connect("drop", self._drop_folder)
        self.import_page.add_controller(drop)
        self.review = Gtk.Button(label="Review sequences", halign=Gtk.Align.END, sensitive=False, css_classes=["suggested-action"])
        self.review.connect("clicked", lambda *_: self.tabs["Sequences"].set_active(True))
        self.import_footer = Gtk.Box(spacing=16, css_classes=["workspace-footer"], visible=False)
        self.scan_status = Gtk.Label(label="Scan complete", xalign=0, hexpand=True)
        self.import_footer.append(self.scan_status)
        self.scan_cancel = Gtk.Button(label="Cancel scan", visible=False)
        self.scan_cancel.connect("clicked", lambda *_: self._cancel_scan())
        self.import_footer.append(self.scan_cancel)
        self.import_footer.append(self.review)
        self.import_page.append(self.import_footer)
        self.sequence_folder = Gtk.Label(xalign=0, css_classes=["heading"])
        sequences_page.append(self.sequence_folder)
        self.sequence_list = Gtk.GridView(model=self.sequence_selection, factory=self._card_factory(True),
                                          min_columns=2, max_columns=3, css_classes=["sequence-grid"])
        sequence_scroll = Gtk.ScrolledWindow(child=self.sequence_list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sequence_scroll.get_vadjustment().connect("value-changed", self._redraw_visible_thumbnails)
        sequences_page.append(sequence_scroll)
        sequence_footer = Gtk.Box(spacing=16, css_classes=["workspace-footer"])
        self.selection_summary = Gtk.Label(xalign=0, hexpand=True)
        sequence_footer.append(self.selection_summary)
        edit = Gtk.Button(label="Open in Framing", css_classes=["suggested-action"])
        edit.connect("clicked", lambda *_: self.tabs["Framing"].set_active(True))
        sequence_footer.append(edit)
        self.sequences_page.append(sequence_footer)
        self.clip_picker = Gtk.MenuButton(sensitive=False, tooltip_text="Choose a sequence to frame")
        self.clip_label = Gtk.Label(label="Choose sequence", ellipsize=3, max_width_chars=24, xalign=0, hexpand=True)
        chooser_face = Gtk.Box(spacing=8)
        chooser_face.append(self.clip_label)
        chooser_face.append(Gtk.Image(icon_name="view-list-symbolic"))
        self.clip_picker.set_child(chooser_face)
        self._included_items = Gtk.SelectionFilterModel.new(self.export_selection)
        choices_factory = Gtk.SignalListItemFactory()
        choices_factory.connect("setup", lambda _factory, item: item.set_child(
            Gtk.Label(xalign=0, ellipsize=3, max_width_chars=60, margin_start=8, margin_end=8,
                      margin_top=8, margin_bottom=8)))
        choices_factory.connect("bind", self._bind_clip_choice)
        self.clip_choices = Gtk.ListView(model=Gtk.NoSelection.new(self._included_items), factory=choices_factory,
                                         single_click_activate=True)
        self.clip_choices.connect("activate", lambda _view, index: self._pick_clip(
            self._sequence_indices[self._included_items.get_item(index).ref]))
        self.clip_picker.set_popover(Gtk.Popover(child=Gtk.ScrolledWindow(child=self.clip_choices, propagate_natural_height=True,
                                                                         propagate_natural_width=True, max_content_height=360)))
        self.framing_page.append(self.clip_picker)
        self.clip_picker.set_halign(Gtk.Align.CENTER)
        self.timing_header = Gtk.CenterBox()
        self.timing_tools = Gtk.Box(spacing=8, css_classes=["timing-tools"])
        self.trim_tool = Gtk.ToggleButton(label="Trim", active=True)
        self.retime_tool = Gtk.ToggleButton(label="Retime"); self.retime_tool.set_group(self.trim_tool)
        self.deflicker_tool = Gtk.ToggleButton(label="Deflicker"); self.deflicker_tool.set_group(self.trim_tool)
        for button in (self.trim_tool, self.retime_tool, self.deflicker_tool):
            self.timing_tools.append(button)
            button.connect("toggled", lambda b: self._show_timing_tool() if b.get_active() else None)
        self.timing_header.set_center_widget(self.timing_tools)
        self.timing_info = Gtk.Label(css_classes=["dim-label", "monospace"])
        self.timing_header.set_end_widget(self.timing_info)
        timing.append(self.timing_header)
        self.retime_workspace = Gtk.Box(spacing=32, homogeneous=True, vexpand=True)
        timing.append(self.retime_workspace)
        heading = Gtk.Box(spacing=16)
        heading.append(Gtk.Label(label="Export", xalign=0, hexpand=True, css_classes=["page-title"]))
        self.export_context = Gtk.Label(label="Select sequences to export", css_classes=["dim-label"])
        heading.append(self.export_context)
        export.append(heading)
        export.append(Gtk.Separator())
        self.delivery_body = Gtk.Box(spacing=36, homogeneous=True, vexpand=True)
        export.append(self.delivery_body)
        self.delivery_settings = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
        self.delivery_body.append(self.delivery_settings)
        self.delivery_settings.append(Gtk.Label(label="Video settings", xalign=0, css_classes=["section-title"]))
        self.delivery_review = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        self.delivery_body.append(self.delivery_review)
        preview_heading = Gtk.Box(spacing=12)
        preview_heading.append(Gtk.Label(label="Framing preview", xalign=0, hexpand=True, css_classes=["section-title"]))
        preview_heading.append(Gtk.Label(label="Current frame", css_classes=["dim-label"]))
        self.delivery_review.append(preview_heading)
        self.export_preview = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True,
                                          css_classes=["trim-preview"])
        self.export_preview.set_size_request(260, 170)
        self.delivery_review.append(self.export_preview)
        self.export_preview_note = Gtk.Label(label="Select a sequence in Framing to review it here.", xalign=0,
                                            wrap=True, css_classes=["dim-label"])
        self.delivery_review.append(self.export_preview_note)
        self.delivery_review.append(Gtk.Separator())
        self.delivery_review.append(Gtk.Label(label="Planned files", xalign=0, css_classes=["section-title"]))
        self.export_destination = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label"])
        self.delivery_review.append(self.export_destination)
        self.planned_files = PlannedFiles()
        self.delivery_review.append(self.planned_files)
        self._delivery_project = None
        self._syncing_delivery = False
        self.format_choice = Choice(FORMATS)
        self.format_choice.set_active_id("mp4")
        self.format_choice.connect("changed", self._format_changed)
        self.codec_combo = Choice(CODEC_NAMES)
        self.codec_combo.set_active_id("h264_mp4")
        self.scale_combo = Choice({"original": "Original / cropped size", "6k": "6K · 6016 px wide", "4k": "4K · 3840 px wide",
                                   "1080p": "1080p · 1920 px wide", "720p": "720p · 1280 px wide", "custom": "Custom dimensions"})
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
        for field in (self.crop_x, self.crop_y):
            child = field.get_first_child()
            while child:
                if isinstance(child, Gtk.Button):
                    child.set_visible(False)
                child = child.get_next_sibling()
        self.crop_width = _entry("Crop width")
        self.crop_height = _entry("Crop height")
        self.retime_enabled = Gtk.CheckButton(label="Retime")
        self.retime_speed = Gtk.SpinButton.new_with_range(0.1, 8, 0.1)
        self.retime_speed.set_value(1)
        self.retime_preset = Gtk.ComboBoxText()
        for pid, (label, _f) in RETIME_PRESETS.items():
            self.retime_preset.append(pid, label)
        self.retime_preset.set_active_id("linear")
        for widget in (self.output_entry, self.custom_width, self.custom_height, self.basename_entry):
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
            (self.retime_speed, "value-changed"),
            (self.input_fps, "value-changed"),
            (self.output_fps, "value-changed"),
            (self.crop_enabled, "toggled"),
        ):
            widget.connect(signal, lambda *_: self._update_preview())

        crop_actions = Gtk.Box(spacing=10, halign=Gtk.Align.CENTER)
        crop_actions.append(self.crop_enabled)
        self.crop_presets = Gtk.MenuButton(tooltip_text="Choose a crop preset")
        preset_face = Gtk.Box(spacing=8)
        preset_face.append(Gtk.Label(label="Crop presets", xalign=0, hexpand=True))
        preset_face.append(Gtk.Image(icon_name="view-list-symbolic"))
        self.crop_presets.set_child(preset_face)
        presets = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        popover = Gtk.Popover(child=presets)
        self.crop_presets.set_popover(popover)
        for label, ratio in (("Square · 1:1", (1, 1)), ("Vertical · 9:16", (9, 16)),
                             ("Portrait · 4:5", (4, 5)), ("Landscape · 16:9", (16, 9))):
            button = Gtk.Button(label=label)
            button.connect("clicked", lambda _, r=ratio: (popover.popdown(), self._preset_crop(*r)))
            presets.append(button)
        crop_actions.append(self.crop_presets)
        framing.append(Gtk.Label(label="Crop", css_classes=["heading"]))
        framing.append(crop_actions)
        for parent, fields in (
            (framing, (("Left", self.crop_x), ("Top", self.crop_y), ("Width", self.crop_width), ("Height", self.crop_height))),
        ):
            grid = Gtk.Grid(row_spacing=8, column_spacing=10, halign=Gtk.Align.CENTER)
            for row, (label, widget) in enumerate(fields):
                caption = Gtk.Label(label=label, xalign=0, mnemonic_widget=widget)
                if parent is framing:
                    widget.set_size_request(72, -1)
                    if isinstance(widget, Gtk.SpinButton):
                        widget.set_width_chars(5)
                    if isinstance(widget, Gtk.Entry):
                        widget.set_width_chars(6)
                        widget.set_max_width_chars(6)
                    grid.attach(caption, row * 2, 0, 1, 1)
                    grid.attach(widget, row * 2 + 1, 0, 1, 1)
                else:
                    grid.attach(caption, 0, row, 1, 1)
                    grid.attach(widget, 1, row, 1, 1)
            parent.append(grid)
        framing.append(Gtk.Label(label="Drag inside the box to move it, or drag an edge or corner to resize.",
                                 wrap=True, xalign=0))
        self._refresh_control_sensitivity()

        self._selected_export_preset = None
        self._removed_export_preset = None
        preset_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        preset_picker = Gtk.Box(spacing=10)
        preset_actions = Gtk.Box(spacing=8)
        preset_box.append(preset_picker)
        preset_box.append(preset_actions)
        preset_picker.append(Gtk.Label(label="Export preset"))
        self.export_presets = Gtk.MenuButton(tooltip_text="Choose an export preset", hexpand=True)
        face = Gtk.Box(spacing=12)
        self.export_preset_label = Gtk.Label(label="Custom settings", xalign=0, hexpand=True)
        face.append(self.export_preset_label)
        face.append(Gtk.Image(icon_name="view-list-symbolic"))
        self.export_presets.set_child(face)
        self.export_preset_popover = Gtk.Popover()
        self.export_preset_popover.connect("notify::visible", lambda p, _: self._refresh_export_presets() if p.get_visible() else None)
        self.export_presets.set_popover(self.export_preset_popover)
        preset_picker.append(self.export_presets)
        save = Gtk.Button(label="Save as preset…")
        save.connect("clicked", lambda *_: self._edit_export_preset())
        preset_actions.append(save)
        self.remove_preset_button = Gtk.Button(label="Remove preset", visible=False)
        self.remove_preset_button.connect("clicked", lambda *_: self._remove_export_preset())
        preset_actions.append(self.remove_preset_button)
        self.undo_preset_button = Gtk.Button(label="Undo removal", visible=False)
        self.undo_preset_button.connect("clicked", lambda *_: self._undo_export_preset_removal())
        preset_actions.append(self.undo_preset_button)
        self.delivery_settings.append(preset_box)
        self.preset_editor = Gtk.Box(spacing=8, visible=False)
        self.preset_editor.append(Gtk.Label(label="Preset name", mnemonic_widget=self.preset_entry))
        self.preset_entry.set_max_length(64)
        self.preset_entry.connect("changed", lambda *_: self._sync_export_preset())
        self.preset_entry.connect("activate", lambda *_: self._save_preset())
        self.preset_editor.append(self.preset_entry)
        self.save_preset_button = Gtk.Button(label="Save preset")
        self.save_preset_button.connect("clicked", lambda *_: self._save_preset())
        self.preset_editor.append(self.save_preset_button)
        cancel_preset = Gtk.Button(label="Cancel")
        cancel_preset.connect("clicked", lambda *_: self.preset_editor.set_visible(False))
        self.preset_editor.append(cancel_preset)
        self.delivery_settings.append(self.preset_editor)

        fields = Gtk.Grid(column_spacing=14, row_spacing=8, column_homogeneous=True)
        for index, (title, widget) in enumerate((("Format", self.format_choice), ("Video codec", self.codec_combo),
                                               ("Resolution", self.scale_combo), ("Frame rate (fps)", self.output_fps))):
            column, row = index % 2, (index // 2) * 2
            fields.attach(Gtk.Label(label=title, xalign=0, css_classes=["dim-label"], mnemonic_widget=widget), column, row, 1, 1)
            fields.attach(widget, column, row+1, 1, 1)
        self.delivery_settings.append(fields)
        self.custom_size_row = Gtk.Box(spacing=10)
        for label, widget in (("Width", self.custom_width), ("Height", self.custom_height)):
            widget.set_hexpand(True); widget.set_width_chars(6)
            self.custom_size_row.append(Gtk.Label(label=label, mnemonic_widget=widget))
            self.custom_size_row.append(widget)
        self.delivery_settings.append(self.custom_size_row)
        self.delivery_settings.append(Gtk.Label(label="Codec profile / bit depth", xalign=0, css_classes=["dim-label"]))
        self.export_profile = Gtk.Label(xalign=0, wrap=True, css_classes=["delivery-profile"])
        self.delivery_settings.append(self.export_profile)
        self.advanced_encoding = Gtk.Expander(label="Advanced encoding")
        advanced = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10)
        quality_row = Gtk.Box(spacing=12)
        quality_row.append(Gtk.Label(label="Quality (CRF)", hexpand=True, xalign=0, mnemonic_widget=self.crf))
        quality_row.append(self.crf)
        advanced.append(quality_row)
        self.encoding_note = Gtk.Label(xalign=0, wrap=True, css_classes=["dim-label"])
        advanced.append(self.encoding_note)
        self.advanced_encoding.set_child(advanced)
        self.delivery_settings.append(self.advanced_encoding)
        self.delivery_settings.append(Gtk.Separator())
        self.delivery_settings.append(Gtk.Label(label="Destination", xalign=0, css_classes=["section-title"]))
        self.delivery_settings.append(Gtk.Label(label="Output folder", xalign=0, css_classes=["dim-label"], mnemonic_widget=self.output_entry))
        folder_row = Gtk.Box(spacing=10)
        self.output_entry.set_hexpand(True)
        folder_row.append(self.output_entry)
        browse_output.set_label("Choose folder…")
        folder_row.append(browse_output)
        self.delivery_settings.append(folder_row)
        self.delivery_settings.append(Gtk.Label(label="Filename prefix", xalign=0, css_classes=["dim-label"], mnemonic_widget=self.basename_entry))
        self.delivery_settings.append(self.basename_entry)
        self.export_mode_note = Gtk.Label(label="Separate files · selection comes from Sequences", xalign=0, wrap=True, css_classes=["dim-label"])
        self.delivery_settings.append(self.export_mode_note)
        self.export_issue = Gtk.Label(xalign=0, wrap=True, css_classes=["error"])
        self.delivery_settings.append(self.export_issue)
        export.append(Gtk.Separator())
        progress_heading = Gtk.Box(spacing=10)
        progress_heading.append(Gtk.Label(label="Render progress", xalign=0, hexpand=True, css_classes=["section-title"]))
        self.render_button = Gtk.Button(label="Export selected", css_classes=["suggested-action"])
        self.render_button.connect("clicked", lambda *_: self._render_selected())
        progress_heading.append(self.render_button)
        self.export_cancel = Gtk.Button(label="Cancel export", sensitive=False)
        self.export_cancel.connect("clicked", lambda *_: self._cancel())
        progress_heading.append(self.export_cancel)
        export.append(progress_heading)
        self.monitor_label = Gtk.Label(label="CPU -, Memory -, GPU -", xalign=0, ellipsize=3, css_classes=["dim-label"])
        export.append(self.monitor_label)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, vexpand=True)
        self.viewer = right
        self.preview_area = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True)
        self.preview_area.set_size_request(220, 140)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._crop_begin)
        drag.connect("drag-update", self._crop_update)
        drag.connect("drag-end", self._crop_end)
        self.preview_area.add_controller(drag)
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
        self.viewer_pair = Gtk.Grid(column_spacing=22, column_homogeneous=True, vexpand=True)
        self.source_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, vexpand=True)
        self.source_heading = Gtk.Label(label="Source", xalign=0, css_classes=["heading"])
        self.source_column.append(self.source_heading)
        self.source_column.append(self.preview_area)
        self.timing_preview = Gtk.AspectFrame(ratio=16/9, obey_child=False, valign=Gtk.Align.START, vexpand=False)
        self.source_dimensions = Gtk.Label(xalign=0, css_classes=["dim-label", "monospace"])
        self.source_column.append(self.source_dimensions)
        self.viewer_pair.attach(self.source_column, 0, 0, 3, 1)
        self.output_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, vexpand=True)
        self.output_column.append(Gtk.Label(label="Output", xalign=0, css_classes=["heading"]))
        self.output_area = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True)
        self.output_column.append(self.output_area)
        self.output_dimensions = Gtk.Label(xalign=1, css_classes=["dim-label", "monospace"])
        self.output_column.append(self.output_dimensions)
        self.viewer_pair.attach(self.output_column, 3, 0, 2, 1)
        right.append(self.viewer_pair)
        right.append(self.preview_label)
        self.crop_panel = framing
        self.crop_panel.add_css_class("crop-panel")
        right.append(framing)
        self.filmstrip = Gtk.DrawingArea(height_request=42, hexpand=True)
        self.filmstrip.set_draw_func(self._draw_filmstrip)
        scrub = Gtk.GestureClick()
        scrub.connect("pressed", lambda _g, _n, x, _y: self.preview_slider.set_value(
            round(max(0, min(1, x / max(1, self.filmstrip.get_width()))) * max(0, self._preview_count() - 1))))
        self.filmstrip.add_controller(scrub)
        right.append(self.filmstrip)
        right.append(self.preview_slider)
        self.preview_controls = controls_row
        right.append(controls_row)
        self.retime_editor = RetimeEditor(self)
        self.retime_workspace.append(Gtk.ScrolledWindow(child=self.retime_editor,
            hscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True, vexpand=True))
        self.trim_editor = TrimEditor(self)
        timing.append(self.trim_editor)
        self.deflicker_editor = DeflickerEditor(self)
        timing.append(self.deflicker_editor)
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=18, margin_top=12)
        self.details.append(Gtk.Separator())
        self.details.append(Gtk.Label(label="File details", xalign=0, css_classes=["section-title"]))
        self.details_grid = Gtk.Grid(column_spacing=32, row_spacing=8, column_homogeneous=True)
        self.detail_values = []
        for index, label in enumerate(("File type", "File size", "Dimensions")):
            self.details_grid.attach(Gtk.Label(label=label, xalign=0, css_classes=["dim-label"]), index, 0, 1, 1)
            value = Gtk.Label(xalign=0)
            self.details_grid.attach(value, index, 1, 1, 1)
            self.detail_values.append(value)
        self.details.append(self.details_grid)
        self.sequence_view.append(self.details)

        self._refresh_control_sensitivity()
        self.progress = Gtk.ProgressBar(show_text=True, text="Ready to export", ellipsize=3)
        export.append(self.progress)
        self.current_progress = Gtk.ProgressBar(show_text=True, text="No active file", ellipsize=3)
        export.append(self.current_progress)
        self.log = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        log_scroll = Gtk.ScrolledWindow(child=self.log, min_content_height=110, max_content_height=160, propagate_natural_height=True)
        self.log_expander = Gtk.Expander(label="Render log", child=log_scroll)
        export.append(self.log_expander)
        self._refresh_delivery()
        self.tabs["Import"].set_active(True)

    def _show_page(self, name: str) -> None:
        if name in ("Sequences", "Framing", "Timing"):
            parent = self.viewer.get_parent()
            if parent:
                parent.remove(self.viewer)
            if name == "Sequences":
                self.sequence_view.insert_child_after(self.viewer, self.sequence_range)
            elif name == "Framing":
                self.framing_page.append(self.viewer)
            else:
                self.retime_workspace.prepend(self.viewer)
        if name in ("Framing", "Timing"):
            parent = self.clip_picker.get_parent()
            if parent is self.framing_page: parent.remove(self.clip_picker)
            elif parent is self.timing_header: parent.set_start_widget(None)
            if name == "Framing": self.framing_page.insert_child_after(self.clip_picker, self.framing_page.get_first_child())
            else: self.timing_header.set_start_widget(self.clip_picker)
        if name != "Timing": self.trim_editor.cancel()
        self.viewer.set_visible(name != "Timing" or self.retime_tool.get_active())
        self._show_timing_tool()
        self.workspace.set_visible_child_name(name)
        self.preview_slider.set_visible(name != "Sequences")
        if name == "Timing" and self.preview_area.get_parent() is self.source_column:
            self.source_column.remove(self.preview_area)
            self.timing_preview.set_child(self.preview_area)
            self.source_column.insert_child_after(self.timing_preview, self.source_heading)
        elif name != "Timing" and self.preview_area.get_parent() is self.timing_preview:
            self.timing_preview.set_child(None)
            self.source_column.remove(self.timing_preview)
            self.source_column.insert_child_after(self.preview_area, self.source_heading)
        self.source_heading.set_label(("Reference area" if self.deflicker_tool.get_active() else "Output preview") if name == "Timing" else "Source")
        if name != "Timing":
            for widget in (self.filmstrip, self.preview_slider, self.preview_controls):
                parent = widget.get_parent()
                if parent is not self.viewer:
                    parent.remove(widget); self.viewer.append(widget)
        self.source_heading.set_visible(name in ("Framing", "Timing"))
        self.output_column.set_visible(name == "Framing")
        self.viewer_pair.get_layout_manager().get_layout_child(self.source_column).set_column_span(3 if name == "Framing" else 5)
        self.crop_panel.set_visible(name == "Framing")
        self.source_dimensions.set_visible(name == "Framing")
        self._update_preview()
        if name == "Export": self._refresh_delivery()
        if name == "Sequences": self._refresh_sequence_order()

    def _show_timing_tool(self) -> None:
        if not hasattr(self, "trim_editor"): return
        self.play_button.set_active(False)
        trimming = self.trim_tool.get_active()
        self.trim_editor.set_visible(trimming)
        deflickering = self.deflicker_tool.get_active()
        self.retime_workspace.set_visible(self.retime_tool.get_active())
        self.deflicker_editor.set_visible(deflickering)
        if self.tabs["Timing"].get_active():
            target = self.deflicker_editor.left if deflickering else self.retime_workspace
            parent = self.viewer.get_parent()
            if parent is not target:
                if parent: parent.remove(self.viewer)
                target.prepend(self.viewer)
            footer = self.deflicker_editor.footer if deflickering else self.viewer
            for widget in (self.filmstrip, self.preview_slider, self.preview_controls):
                parent = widget.get_parent()
                if parent is not footer:
                    if parent: parent.remove(widget)
                    footer.append(widget)
            self.source_heading.set_label("Reference area" if deflickering else "Output preview")
        if self.tabs["Timing"].get_active():
            self.viewer.set_visible(not trimming)
            if trimming:
                self.trim_editor.set_context(self._preview_sequence(), self._settings())
            else:
                self.trim_editor.cancel()
                if deflickering: self.deflicker_editor.set_context(self._preview_sequence(), self._settings())
                else: self.retime_editor.set_context(self._preview_sequence(), self._settings())
            self._update_preview()

    def _set_timing_settings(self, settings: RenderSettings, commit=True) -> None:
        sequence = self._preview_sequence()
        if sequence is None: return
        TimingMap(settings, sequence.frame_count).output_frames
        validate_deflicker(settings)
        self.play_button.set_active(False)
        self._applying_project = True
        try:
            self._apply_render_settings(settings)
        finally:
            self._applying_project = False
        if commit: self._commit_project_from_ui()
        self._update_preview()

    def _drop_folder(self, _target, file, _x, _y) -> bool:
        path = file.get_path()
        if not path:
            return False
        self.input_entry.set_text(path)
        self._scan()
        return True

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
            trim_start=self._trim_start, trim_end=self._trim_end, hold_seconds=self._hold_seconds,
            retime_enabled=self.retime_enabled.get_active(),
            retime_speed=self.retime_speed.get_value(),
            retime_preset=self.retime_preset.get_active_id() or "linear",
            retime_nodes=self._retime_nodes,
            deflicker_enabled=self._deflicker_enabled, deflicker_strength=self._deflicker_strength,
            deflicker_window=self._deflicker_window, deflicker_region=self._deflicker_region,
        )

    def _project_from_ui(self) -> Project:
        base = self.history.current
        settings = self._settings()
        known = self._sequence_indices
        checked = [self._catalog.get_item(index).ref for index in self._included_indices()]
        checked_refs = set(checked)
        selected = [ref for ref in base.selected_sequences if ref not in known or ref in checked_refs]
        selected_refs = set(selected)
        selected.extend(ref for ref in checked if ref not in selected_refs)
        crops = dict(base.crops)
        default_crop = Crop.of(base.settings)
        if self.active_ref in known:
            crop = Crop.of(settings)
            if crop == default_crop:
                crops.pop(self.active_ref, None)
            else:
                crops[self.active_ref] = crop
        timings = dict(base.timings)
        default_timing = Timing.of(base.settings if self.active_ref is not None else settings)
        if self.active_ref is not None:
            timing = Timing.of(settings)
            if timing == default_timing:
                timings.pop(self.active_ref, None)
            else:
                timings[self.active_ref] = timing
        return Project(self._scanned_root, self.output_entry.get_text(), default_timing.apply(default_crop.apply(settings)),
                       tuple(selected), tuple(crops.items()), self.active_ref, tuple(timings.items()),
                       self.sequence_mode.get_active_id() == "combined" if hasattr(self, "sequence_mode") else base.combine_sequences)

    def _commit_project_from_ui(self) -> None:
        if not self._applying_project:
            sequence = self._preview_sequence()
            try:
                settings = self._settings()
                if sequence: TimingMap(settings, sequence.frame_count).output_frames
            except ValueError as error:
                self._applying_project = True
                try:
                    self._apply_render_settings(self.history.current.settings_for(self.active_ref))
                finally:
                    self._applying_project = False
                self._toast(str(error))
                return
            self.history.commit(self._project_from_ui())
            self._refresh_control_sensitivity()
            self._refresh_document_state()
            self._redraw_viewers()

    def _apply_project(self, project: Project) -> None:
        needs_scan = self._scanned_root != project.input_folder
        if needs_scan:
            self._cancel_scan()
        self._applying_project = True
        try:
            self.input_entry.set_text(project.input_folder)
            self.output_entry.set_text(project.output_folder)
            if self._scanned_root != project.input_folder:
                self._populate_sequences(project.input_folder, [])
            self._restore_selection(project)
            self._apply_render_settings(project.settings_for(self.active_ref) if self.active_ref else project.settings)
            if hasattr(self, "sequence_mode"):
                self.sequence_mode.set_active_id("combined" if project.combine_sequences else "separate")
        finally:
            self._applying_project = False
        self._update_preview()
        self._refresh_control_sensitivity()
        self._refresh_document_state()
        if needs_scan and project.input_folder:
            self._request_scan(_ScanRequest("apply", project=project))

    def _apply_render_settings(self, settings: RenderSettings) -> None:
        self._trim_start, self._trim_end, self._hold_seconds = settings.trim_start, settings.trim_end, settings.hold_seconds
        self._retime_nodes = settings.retime_nodes
        self._deflicker_enabled, self._deflicker_strength = settings.deflicker_enabled, settings.deflicker_strength
        self._deflicker_window, self._deflicker_region = settings.deflicker_window, settings.deflicker_region
        if isinstance(self.codec_combo, Choice): self.codec_combo.set_choices(CODEC_NAMES)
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

    def _populate_sequences(self, root: str, sequences: list[Sequence]) -> None:
        self._stop_image_previews()
        self.sequences = sequences
        self._scanned_root = root
        self._preview_index = 0
        self._preview_sig = None
        self._preview_path = None
        items = [_CatalogItem(seq) for seq in sequences]
        self._sequence_indices = {item.ref: index for index, item in enumerate(items)}
        self._catalog.splice(0, self._catalog.get_n_items(), items)
        self.review.set_sensitive(bool(sequences))
        self.review.set_label(f"Review {len(sequences)} sequences")
        self.folder_title.set_label(Path(root).name)
        self.folder_summary.set_label(f"{sum(seq.frame_count for seq in sequences):,} images    ·    {len(sequences)} sequences")
        self.sequence_folder.set_label(f"{Path(root).name}    ·    {len(sequences)} sequences")
        for widget in (self.folder_card, self.sample_heading, self.import_footer):
            widget.set_visible(bool(sequences))
        self.import_state.set_visible_child_name("samples" if sequences else "empty")

    def _included_indices(self) -> list[int]:
        included = self.export_selection.get_selection()
        return [included.get_nth(index) for index in range(included.get_size())]

    def _restore_selection(self, project: Project) -> None:
        selected = Gtk.Bitset.new_empty()
        for ref in project.selected_sequences:
            index = self._sequence_indices.get(ref)
            if index is not None:
                selected.add(index)
        self.export_selection.set_selection(selected, Gtk.Bitset.new_range(0, len(self.sequences)))
        self.active_ref = project.active_sequence
        if self.active_ref is None:
            index = selected.get_minimum() if not selected.is_empty() else 0
            self.active_ref = self._catalog.get_item(index).ref if self.sequences else None
        index = self._sequence_indices.get(self.active_ref, Gtk.INVALID_LIST_POSITION)
        self.clip_label.set_label(self.sequences[index].frames[0].name if index != Gtk.INVALID_LIST_POSITION else "Choose sequence")
        self.sequence_selection.set_selected(index)

    def _card_factory(self, sequence_card: bool):
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", self._setup_card, sequence_card)
        factory.connect("bind", self._bind_card, sequence_card)
        factory.connect("unbind", self._unbind_card)
        factory.connect("teardown", self._teardown_card)
        return factory

    def _setup_card(self, _factory, item, sequence_card: bool) -> None:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6,
                       css_classes=["sequence-card" if sequence_card else "sample-card"])
        item.picture = _ThumbnailArea(hexpand=True)
        item.picture.set_draw_func(lambda area, ctx, w, h: self._draw_thumbnail(ctx, w, h,
            self._get_thumbnail(area, item.get_item().sequence.frames[item.get_item().sequence.frame_count // 2])
            if item.get_item() is not None else None))
        item.check = None
        if sequence_card:
            overlay = Gtk.Overlay(child=item.picture)
            item.check = Gtk.CheckButton(halign=Gtk.Align.START, valign=Gtk.Align.START,
                                         margin_start=8, margin_top=8)
            item.check_handler = item.check.connect("toggled", self._card_checked, item)
            overlay.add_overlay(item.check)
            card.append(overlay)
        else:
            card.append(item.picture)
        item.title_label = Gtk.Label(xalign=0, ellipsize=3, css_classes=["heading" if sequence_card else "monospace"])
        item.subtitle_label = Gtk.Label(xalign=0, ellipsize=3,
                                        css_classes=["dim-label", "monospace"] if sequence_card else ["dim-label"])
        if sequence_card:
            item.title_label.set_margin_start(8)
            item.subtitle_label.set_margin_start(8)
            item.subtitle_label.set_margin_bottom(8)
        card.append(item.title_label)
        card.append(item.subtitle_label)
        item.set_child(card)

    def _bind_card(self, _factory, item, sequence_card: bool) -> None:
        self._bound_cards.add(item)
        self._thumbnail_areas.add(item.picture)
        sequence = item.get_item().sequence
        sample = sequence.frames[sequence.frame_count // 2]
        caption = f"{sequence.directory.name} · {sequence.frames[0].name}"
        item.get_child().set_tooltip_text(caption)
        item.title_label.set_label(sequence.frames[0].stem if sequence_card else sample.name)
        item.subtitle_label.set_label(f"{sequence.frame_count} frames" if sequence_card else f"Sequence {sequence.frames[0].stem}")
        if item.check is not None:
            item.check.set_tooltip_text(f"Include {caption} in export")
            item.check.set_active(self.export_selection.is_selected(item.get_position()))
        item.picture.set_tooltip_text(None)
        item.picture.queue_draw()

    def _unbind_card(self, _factory, item) -> None:
        self._bound_cards.discard(item)
        self._thumbnail_areas.discard(item.picture)
        for path, areas in list(self._thumbnail_pending.items()):
            areas.discard(item.picture)
            if not areas:
                del self._thumbnail_pending[path]
        if self._thumbnail_active:
            self._thumbnail_active[2].discard(item.picture)

    def _teardown_card(self, factory, item) -> None:
        self._unbind_card(factory, item)
        item.picture.set_draw_func(None)
        if item.check is not None:
            item.check.disconnect(item.check_handler)
        item.set_child(None)

    def _card_checked(self, check, item) -> None:
        if item.get_item() is None:
            return
        index = item.get_position()
        if check.get_active() == self.export_selection.is_selected(index):
            return
        if check.get_active():
            self.export_selection.select_item(index, False)
        else:
            self.export_selection.unselect_item(index)

    def _export_selection_changed(self, _selection, _position, _count) -> None:
        for item in self._bound_cards:
            if item.check is not None and item.get_item() is not None:
                item.check.set_active(self.export_selection.is_selected(item.get_position()))
        self._commit_project_from_ui()

    @staticmethod
    def _bind_clip_choice(_factory, item) -> None:
        sequence = item.get_item().sequence
        item.get_child().set_label(f"{sequence.directory.name} · {sequence.frames[0].name}")

    def _scan(self) -> None:
        root = self.input_entry.get_text().strip()
        if not root:
            self._toast("Choose an image folder to scan.")
            return
        if self._saving:
            self._toast("Wait for the project save to finish.")
            return
        self._request_scan(_ScanRequest("import", root, self._project_from_ui()))

    def _set_scan_busy(self, busy: bool) -> None:
        self._scan_busy = busy
        self.scan_cancel.set_visible(busy)
        self.scan_status.set_label("Scanning folders…" if busy else "Scan complete")
        self.import_footer.set_visible(busy or bool(self.sequences))
        self.review.set_sensitive(not busy and bool(self.sequences))
        self.samples.set_sensitive(not busy)
        for name in ("Sequences", "Framing", "Timing", "Export"):
            self.workspace.get_child_by_name(name).set_sensitive(not busy)
        self._refresh_document_state()

    def _cancel_scan(self) -> None:
        self._scan_generation += 1
        self._scan_pending = None
        if self._scan_active:
            self._scan_active.set()
        self._set_scan_busy(False)
        self.input_entry.set_text(self._scanned_root)

    def _stop_background_work(self) -> None:
        self._closed = True
        self._cancel()
        self._cancel_scan()
        self._stop_image_previews()
        if hasattr(self, "planned_files"): self.planned_files.close()
        if self._image_executor is not None:
            self._image_executor.shutdown(wait=False)
            self._image_executor = None

    def _request_scan(self, request: _ScanRequest) -> None:
        if self._saving:
            self._toast("Wait for the project save to finish.")
            return
        self._cancel_scan()
        self._scan_pending = (self._scan_generation, request)
        self._set_scan_busy(True)
        self.input_entry.set_text(request.root if request.kind == "import" else self._scanned_root)
        self._start_scan()

    def _start_scan(self) -> None:
        if self._scan_active is not None or self._scan_pending is None:
            return
        generation, request = self._scan_pending
        self._scan_pending = None
        cancel = self._scan_active = threading.Event()
        try:
            threading.Thread(target=self._scan_worker, args=(generation, request, cancel), daemon=True).start()
        except RuntimeError as error:
            GLib.idle_add(self._scan_done, generation, request, None, str(error))

    def _scan_worker(self, generation, request, cancel) -> None:
        result = error = None
        try:
            project = load_project(request.path) if request.kind == "open" else request.project
            root = str(Path(request.root).resolve()) if request.kind == "import" else project.input_folder
            if request.kind == "import" and not Path(root).is_dir():
                raise ValueError("Choose a readable image folder to scan.")
            sequences = scan_tree(root, cancel.is_set) if root else []
            if request.kind != "import" or root == project.input_folder:
                refs = set(project.selected_sequences) | {ref for ref, _ in project.crops} | {ref for ref, _ in project.timings}
                if project.active_sequence:
                    refs.add(project.active_sequence)
                external = {Path(ref.directory) for ref in refs} - {Path(root)}
                for folder in sorted(external):
                    if folder.parent != Path(root):
                        sequences.extend(seq for seq in find_sequences(folder, cancel.is_set) if SequenceRef.of(seq) in refs)
            else:
                project = replace(project, input_folder=root, selected_sequences=tuple(map(SequenceRef.of, sequences)),
                                  active_sequence=None, crops=(), timings=())
            for sequence in sequences:
                TimingMap(project.settings_for(SequenceRef.of(sequence)), sequence.frame_count).output_frames
            missing = project.missing_paths() if request.kind in {"open", "relink", "apply"} and not cancel.is_set() else []
            result = root, project, sequences, missing
        except Exception as failure:
            error = str(failure)
        GLib.idle_add(self._scan_done, generation, request, result, error)

    def _scan_done(self, generation, request, result, error) -> bool:
        self._scan_active = None
        if generation == self._scan_generation:
            self._set_scan_busy(False)
            if error is not None:
                self.input_entry.set_text(self._scanned_root)
                self._toast(f"Could not read folders or project: {error}")
            else:
                root, project, sequences, missing = result
                self._applying_project = True
                try:
                    self._populate_sequences(root, sequences)
                    self._restore_selection(project)
                finally:
                    self._applying_project = False
                if request.kind == "import":
                    project = replace(project, active_sequence=self.active_ref)
                if request.kind == "open":
                    self.project_path = request.path
                    self._missing_paths = []
                    self.history = ProjectHistory(project)
                    self.saved_project = project
                elif request.kind != "apply":
                    self.history.commit(project)
                self._apply_project(project)
                if request.kind == "open":
                    self.tabs["Framing" if sequences else "Import"].set_active(True)
                if missing:
                    self._show_missing_paths(missing)
                elif request.kind == "open":
                    self._toast(f"Opened {request.path.name}.")
                elif request.kind == "relink":
                    self._missing_paths = []
                    self._toast("Project paths updated.")
        self._start_scan()
        return False

    def _inspect_sample(self, index: int) -> None:
        self.sequence_selection.set_selected(index)
        self.tabs["Sequences"].set_active(True)

    def _pick_clip(self, index: int) -> None:
        self.clip_picker.popdown()
        self.sequence_selection.set_selected(index)

    def _grid_selected(self, selection, _property) -> None:
        index = selection.get_selected()
        if self._applying_project or index == Gtk.INVALID_LIST_POSITION:
            return
        ref = self._catalog.get_item(index).ref
        if ref != self.active_ref:
            project = replace(self._project_from_ui(), active_sequence=ref)
            self.history.commit(project)
            self._preview_index = 0
            self._apply_project(project)

    def _render_selected(self) -> None:
        if self._rendering:
            self._toast("A render is already running.")
            return
        selected = [self.sequences[index] for index in self._included_indices()]
        if not selected:
            self._toast("No sequences selected.")
            return
        output_text = self.output_entry.get_text()
        if not output_text.strip():
            self._toast("Choose an output folder.")
            return
        try:
            output_dir = Path(output_text).expanduser()
            project = self._project_from_ui()
            selected = project.ordered_sequences(self.sequences)
        except (OSError, RuntimeError, ValueError) as error:
            self._toast(f"Cannot start render: {error}")
            return
        self._rendering = True
        self._cancel_requested = False
        self._peak_cpu = self._peak_mem = self._peak_gpu = None
        self.runner = FFmpegRunner()
        self.render_button.set_sensitive(False)
        self._pending_export = (selected, output_dir, project)
        if hasattr(self, "sequence_mode"):
            self.sequence_mode.set_sensitive(False)
            self.order_button.set_sensitive(False)
        if hasattr(self, "delivery_body"):
            self.delivery_settings.set_sensitive(False)
            self.export_cancel.set_sensitive(True)
            self.current_progress.set_fraction(0)
            self.current_progress.set_text("Waiting for preview resources…")
            self.log.get_buffer().set_text("")
        self.play_button.set_active(False)
        self.play_button.set_sensitive(False)
        self.progress.set_fraction(0)
        self.progress.set_text("Preparing export…")
        self.progress.set_show_text(True)
        try:
            GLib.timeout_add(50, self._start_queued_export)
        except RuntimeError as error:
            self._render_finished(f"Cannot queue export: {error}")

    def _start_queued_export(self) -> bool:
        if self._pending_export is None:
            return False
        # Export owns processing after all preview resources have been released.
        try:
            self._clear_playback()
        except Exception as error:
            self._render_finished(f"Cannot release playback resources: {error}")
            return False
        if self._still_runner:
            self._still_runner.cancel()
        if self._playback_building or self._still_runner or self._playback_closing:
            return True
        selected, output_dir, project = self._pending_export
        self._pending_export = None
        self.progress.set_text("Starting export…")
        self.progress.set_show_text(True)
        try:
            threading.Thread(target=self._render_worker, args=(selected, output_dir, project), daemon=True).start()
        except RuntimeError as error:
            self._render_finished(f"Cannot start render: {error}")
        return False

    def _render_worker(self, selected: list[Sequence], output_dir: Path, project: Project) -> None:
        message = "Render queue finished."
        try:
            _validate_source_crops(project, selected)
            if project.combine_sequences:
                code = render_combined(project, selected, output_dir, self.runner,
                    self._preview_cache_root()/'export-analysis',
                    status=lambda phase,name,frame,total:GLib.idle_add(self._export_status,phase,1,1,name,frame,total),
                    log=lambda text:GLib.idle_add(self._append_log,text))
                if code:
                    message = "Render cancelled." if self._cancel_requested else "Combined export failed; see the log."
                else:
                    GLib.idle_add(self._append_log,f"Completed combined file: {combined_path(project,output_dir)}")
                return
            output_dir.mkdir(parents=True, exist_ok=True)
            jobs = []
            for job_index, sequence in enumerate(selected, start=1):
                if self._cancel_requested:
                    message = "Render cancelled."
                    return
                settings = project.settings_for(SequenceRef.of(sequence))
                planning = replace(settings, deflicker_enabled=False)
                command, destination = ffmpeg_command(sequence, output_dir, planning)
                command = native_command(sequence, planning, destination, command)
                if settings.deflicker_enabled and settings.deflicker_strength > 0 and "--ptm-native=1" not in command:
                    raise ValueError("Deflicker export requires the native renderer")
                assert self.runner is not None
                if "--ptm-native=1" in command:
                    GLib.idle_add(self._export_status, "Checking", job_index, len(selected), destination.name)
                    GLib.idle_add(self._append_log, f"Checking {destination.name}")
                    with DECODE_LOCK:
                        code = self.runner.run([*command, "--preflight", "1"],
                                               on_log=lambda msg: GLib.idle_add(self._append_log, msg))
                    if code != 0:
                        message = "Render cancelled." if self._cancel_requested else f"Export checks failed for {destination.name}; see the log."
                        return
                timing = TimingMap(settings, sequence.frame_count)
                total = timing.trimmed_count if "--ptm-native=1" in command else timing.output_frames
                jobs.append((sequence, command, destination, total))
            for index, (sequence, command, destination, total) in enumerate(jobs, start=1):
                if self._cancel_requested:
                    message = "Render cancelled."
                    break
                GLib.idle_add(self._append_log, f"Rendering {destination.name}")
                assert self.runner is not None
                settings = project.settings_for(SequenceRef.of(sequence))
                exposure = ExposureSession()
                try:
                    GLib.idle_add(self._export_status, "Rendering", index, len(jobs), destination.name)
                    if settings.deflicker_enabled and settings.deflicker_strength > 0:
                        GLib.idle_add(self._append_log, f"Analyzing brightness for {destination.name}")
                        exposure.prepare(sequence, settings, self._preview_cache_root()/'export-analysis', self.runner,
                                         lambda frame,total, i=index, n=destination.name: GLib.idle_add(self._export_status, "Analyzing", i, len(jobs), n, frame, total))
                        exposure.verify(self.runner)
                        command = native_command(sequence, settings, destination, command, exposure=exposure)
                    with DECODE_LOCK:
                        code = self.runner.run(command, total, lambda frame, total, i=index, n=destination.name: GLib.idle_add(self._export_status, "Rendering", i, len(jobs), n, frame, total), lambda msg: GLib.idle_add(self._append_log, msg))
                finally:
                    exposure.close()
                if code != 0:
                    message = "Render cancelled." if self._cancel_requested else f"Render failed for {destination.name}; see the log."
                    break
                GLib.idle_add(self._export_status, "Rendering", index, len(jobs), destination.name, total, total)
                GLib.idle_add(self._append_log, f"Completed {index}/{len(jobs)}: {destination}")
        except Exception as error:
            message = "Render cancelled." if self._cancel_requested else f"Render failed: {error}"
        finally:
            GLib.idle_add(self._render_finished, message)

    def _cancel(self) -> None:
        if self._rendering and self.runner:
            self._cancel_requested = True
            self.runner.cancel()
            if self._pending_export is not None:
                self._pending_export = None
                self._render_finished("Queued export cancelled.")
                return
            self._toast("Cancellation requested.")

    def _close_requested(self, *_: object) -> bool:
        if self._saving:
            self._toast("Wait for the project save to finish.")
            return True
        self._cancel_scan()
        if self.history.current != self.saved_project:
            self._guard_edits(self._discard_and_close)
            return True
        self._cancel()
        self._stop_background_work()
        return False

    def _discard_and_close(self) -> None:
        if self._saving:
            return
        self._cancel()
        self._stop_background_work()
        self.get_application().quit()

    def _guard_edits(self, proceed) -> None:
        if self.history.current == self.saved_project:
            proceed()
            return
        name = self.project_path.name if self.project_path else "Untitled project"
        dialog = Adw.AlertDialog(heading="Save your changes?", body=f"{name} has unsaved changes.")
        dialog.add_response("cancel", "Cancel")
        dialog.add_response("discard", "Discard changes")
        dialog.add_response("save", "Save")
        dialog.set_default_response("save")
        dialog.set_close_response("cancel")
        dialog.set_response_appearance("discard", Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.set_response_appearance("save", Adw.ResponseAppearance.SUGGESTED)

        def respond(_dialog, response):
            if response == "discard":
                proceed()
            elif response == "save":
                self._save_project_file(after_save=proceed)

        dialog.connect("response", respond)
        dialog.present(self)

    def _format_changed(self, *_args) -> None:
        if self._syncing_delivery:
            return
        format_id = self.format_choice.get_active_id()
        choices = {key: label for key, label in CODEC_NAMES.items() if CODECS[key].extension == "." + format_id}
        self.codec_combo.set_choices(choices)
        if self.codec_combo.get_active_id() not in choices:
            self.codec_combo.set_active_id(next(iter(choices)))

    def _refresh_delivery(self) -> None:
        if self._rendering or self._syncing_delivery or not self.tabs["Export"].get_active():
            return
        codec_id = self.codec_combo.get_active_id() or "h264_mp4"
        codec = CODECS[codec_id]
        self._syncing_delivery = True
        try:
            self.format_choice.set_active_id(codec.extension[1:])
            self.codec_combo.set_choices({key: label for key, label in CODEC_NAMES.items()
                                         if CODECS[key].extension == codec.extension})
        finally:
            self._syncing_delivery = False
        self.export_profile.set_label(PROFILES[codec_id])
        self.crf.set_sensitive(codec.crf is not None)
        self.custom_size_row.set_visible(self.scale_combo.get_active_id() == "custom")
        self.encoding_note.set_label((f"{codec.preset.capitalize()} encoder preset · lower CRF gives higher quality."
                                      if codec.preset else "Quality is fixed by the selected codec profile; CRF is not used."))
        try:
            project = self._project_from_ui()
            from .engine import render_settings_from_dict
            from dataclasses import asdict
            render_settings_from_dict(asdict(project.settings))
        except (ValueError, TypeError) as error:
            self.export_issue.set_label(f"Check delivery settings: {error}")
            self.export_issue.set_visible(True)
            self.render_button.set_sensitive(False)
            self._delivery_project = None
            self.planned_files.refresh(Project(), [])
            return
        try:
            selected = project.ordered_sequences(self.sequences)
        except ValueError as error:
            self.export_issue.set_label(str(error)); self.export_issue.set_visible(True)
            self.render_button.set_sensitive(False)
            self._delivery_project = None; self.planned_files.refresh(Project(), [])
            return
        files = 1 if project.combine_sequences and selected else len(selected)
        self.export_context.set_label(f"{len(selected)} sequences · {files} output {'file' if files == 1 else 'files'} · From Sequences")
        self.export_mode_note.set_label(("Combined file · order comes from Sequences" if project.combine_sequences else "Separate files · selection comes from Sequences"))
        destination = str(Path(project.output_folder).expanduser()) if project.output_folder.strip() else "Choose an output folder"
        self.export_destination.set_label(destination)
        self.export_destination.set_tooltip_text(destination)
        self.export_issue.set_label("" if selected else "Select sequences in the Sequences tab.")
        self.export_issue.set_visible(not selected)
        self.render_button.set_sensitive(bool(selected) and bool(project.output_folder.strip()))
        signature = (project, tuple(id(sequence) for sequence in selected))
        if signature != self._delivery_project:
            self._delivery_project = signature
            self.planned_files.refresh(project, selected)

    def _export_status(self, phase, index, count, name, value=0, total=None) -> bool:
        fraction = min(max(value / total, 0), 1) if total else 0
        overall = ((index - 1 + (fraction if phase == "Rendering" else 0)) / count) if phase != "Checking" else 0
        self.progress.set_fraction(overall)
        self.progress.set_text(f"Overall · {min(index, count)} of {count} files · {overall:.0%}")
        self.current_progress.set_fraction(fraction)
        detail = f" · {value} / {total} frames" if total else ""
        self.current_progress.set_text(f"{phase} · {name}{detail}")
        return False

    def _sequence_mode_changed(self, *_args) -> None:
        if self._applying_project:
            return
        self.history.commit(self._project_from_ui())
        self._refresh_document_state()
        self._refresh_sequence_order()

    def _setup_order_row(self, _factory, item) -> None:
        row = Gtk.Box(spacing=8, margin_top=6, margin_bottom=6)
        item.order_label = Gtk.Label(xalign=0, ellipsize=3, hexpand=True, max_width_chars=40)
        row.append(item.order_label)
        item.move_up = Gtk.Button(icon_name='go-up-symbolic', tooltip_text='Move sequence earlier')
        item.move_down = Gtk.Button(icon_name='go-down-symbolic', tooltip_text='Move sequence later')
        for button, step in ((item.move_up,-1),(item.move_down,1)):
            button.connect('clicked',lambda _,d=step:self._move_sequence(item.get_item().ref,d) if item.get_item() else None)
            row.append(button)
        item.set_child(row)

    def _bind_order_row(self, _factory, item) -> None:
        sequence = item.get_item().sequence
        item.order_label.set_label(f"{item.get_position()+1}. {sequence.directory.name} · {sequence.frames[0].stem}")
        item.move_up.set_sensitive(item.get_position()>0)
        item.move_down.set_sensitive(item.get_position()+1<self.order_model.get_n_items())

    def _refresh_sequence_order(self) -> None:
        if not hasattr(self,'order_model') or not self.tabs['Sequences'].get_active():
            return
        project = self._project_from_ui()
        items = [_CatalogItem(self.sequences[self._sequence_indices[ref]]) for ref in project.selected_sequences if ref in self._sequence_indices]
        self.order_model.splice(0,self.order_model.get_n_items(),items)
        self.order_button.set_sensitive(len(items)>0 and not self._rendering)

    def _move_sequence(self, ref, direction) -> None:
        project = self._project_from_ui().move_sequence(ref,direction)
        self.history.commit(project)
        self._refresh_sequence_order()
        self._refresh_document_state()

    def _refresh_export_presets(self) -> None:
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        def choice(name, path=None):
            button = Gtk.Button(label=name, halign=Gtk.Align.FILL, css_classes=["flat"])
            button.connect("clicked", lambda *_: (self.export_preset_popover.popdown(), self._load_preset(name, path)))
            rows.append(button)
        rows.append(Gtk.Label(label="Built-in", xalign=0, css_classes=["dim-label"]))
        for name in EXPORT_BUILTINS:
            choice(name)
        rows.append(Gtk.Separator())
        rows.append(Gtk.Label(label="Saved", xalign=0, css_classes=["dim-label"]))
        try:
            paths = list_presets()
            for path in paths:
                choice(path.stem, path)
            if not paths:
                rows.append(Gtk.Label(label="No saved presets", css_classes=["dim-label"]))
        except OSError as error:
            rows.append(Gtk.Label(label=f"Could not read presets: {error}", wrap=True))
        scroll = Gtk.ScrolledWindow(max_content_height=320, propagate_natural_height=True,
                                   hscrollbar_policy=Gtk.PolicyType.NEVER, child=rows)
        self.export_preset_popover.set_child(scroll)

    def _sync_export_preset(self) -> None:
        selected = self._selected_export_preset
        label = "Custom settings"
        if selected:
            name, settings, path = selected
            try:
                modified = export_values(self._settings()) != export_values(settings)
            except ValueError:
                modified = True
            label = name + (" (modified)" if modified else "")
        self.export_preset_label.set_label(label)
        saved = selected is not None and selected[2] is not None
        self.remove_preset_button.set_visible(saved)
        updating = saved and self.preset_entry.get_text().strip() == selected[0]
        self.save_preset_button.set_label("Update preset" if updating else "Save preset")

    def _edit_export_preset(self) -> None:
        selected = self._selected_export_preset
        self.preset_entry.set_text(selected[0] if selected and selected[2] else "")
        self.preset_editor.set_visible(True)
        self.preset_entry.grab_focus()

    def _save_preset(self) -> None:
        name = self.preset_entry.get_text().strip()
        try:
            selected = self._selected_export_preset
            updating = selected is not None and selected[2] is not None and name == selected[0]
            if any(p.stem.casefold() == name.casefold() and not (updating and p == selected[2]) for p in list_presets()):
                raise ValueError("That name is in use. Choose a different name.")
            settings = self._settings()
            path = save_export_preset(name, settings, overwrite=updating)
            self._selected_export_preset = (name, settings, path)
            self.preset_editor.set_visible(False)
            self._sync_export_preset()
            self._toast(f"Saved {name}.")
        except (OSError, ValueError) as error:
            self._toast(f"Could not save preset: {error}")

    def _load_preset(self, name: str | None = None, path: Path | None = None) -> None:
        name = name or self.preset_entry.get_text().strip() or "Default"
        try:
            if path is None and name in EXPORT_BUILTINS:
                settings = EXPORT_BUILTINS[name]
            else:
                path = path or find_preset(name)
                if path is None:
                    self._toast(f"No preset named {name!r}.")
                    return
                settings = load_preset(path)
            if not 1 <= settings.output_fps <= 120:
                raise ValueError("This interface supports output frame rates from 1 to 120 fps.")
            current = self._project_from_ui()
            project = replace(current, settings=apply_export_preset(current.settings, settings))
            self.history.commit(project)
            self._selected_export_preset = (name, settings, path)
            self._apply_project(project)
            self.preset_editor.set_visible(False)
            self._sync_export_preset()
            self._toast(f"Loaded {name}.")
        except (OSError, ValueError, TypeError) as error:
            self._toast(f"Could not load preset: {error}")

    def _remove_export_preset(self) -> None:
        selected = self._selected_export_preset
        if not selected or selected[2] is None:
            return
        name = selected[0]
        try:
            contents = remove_export_preset(name)
            self._removed_export_preset = (name, contents)
            self._selected_export_preset = None
            self.preset_editor.set_visible(False)
            self.undo_preset_button.set_visible(True)
            self._sync_export_preset()
            self._toast(f"Removed {name}. Export settings are unchanged.")
        except (OSError, ValueError) as error:
            self._toast(f"Could not remove preset: {error}")

    def _undo_export_preset_removal(self) -> None:
        if self._removed_export_preset is None:
            return
        name, contents = self._removed_export_preset
        try:
            restore_export_preset(name, contents)
            self._removed_export_preset = None
            self.undo_preset_button.set_visible(False)
            self._toast(f"Restored {name}.")
        except FileExistsError:
            self._toast("Could not restore preset: that name is in use. The newer preset has been kept.")
        except (OSError, ValueError) as error:
            self._toast(f"Could not restore preset: {error}")

    def _new_project(self, *_: object) -> None:
        self._cancel_scan()
        self._guard_edits(self._reset_project)

    def _reset_project(self) -> None:
        if self._saving:
            return
        self._cancel_scan()
        self._missing_paths = []
        self.project_path = None
        self.history = ProjectHistory()
        self.saved_project = self.history.current
        self._apply_project(self.history.current)
        self.tabs["Import"].set_active(True)
        self._toast("New project.")

    def _open_project(self, *_: object) -> None:
        self._cancel_scan()
        self._guard_edits(self._choose_project)

    def _choose_project(self) -> None:
        dialog = Gtk.FileDialog(title="Open project")
        dialog.open(self, None, self._project_opened)

    def _project_opened(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        try:
            file = dialog.open_finish(result)
            if not file or not file.get_path():
                return
            self._request_scan(_ScanRequest("open", path=Path(file.get_path())))
        except (GLib.Error, OSError, ValueError, TypeError, KeyError) as error:
            if isinstance(error, GLib.Error) and error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                return
            self._toast(f"Could not open project: {error}")

    def _show_missing_paths(self, paths: list[str]) -> None:
        self._missing_paths = paths
        names = ", ".join(Path(path).name for path in paths)
        dialog = Adw.AlertDialog(heading="Project paths need updating", body=f"Missing: {names}")
        dialog.add_response("choose", "Choose Folder")
        dialog.add_response("ok", "Continue offline")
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
            self._request_scan(_ScanRequest("relink", project=project))
        except GLib.Error:
            pass

    def _save_project_file(self, *_: object, after_save=None) -> None:
        if self.project_path:
            self._write_project(self.project_path, after_save)
        else:
            self._save_as(after_save=after_save)

    def _save_as(self, *_: object, after_save=None) -> None:
        dialog = Gtk.FileDialog(title="Save project as")
        dialog.set_initial_name(self.project_path.name if self.project_path else "timelapse.tlmaker")
        dialog.save(self, None, lambda chooser, result: self._project_saved(chooser, result, after_save))

    def _project_saved(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, after_save=None) -> None:
        try:
            file = dialog.save_finish(result)
            if file and file.get_path():
                self._write_project(Path(file.get_path()), after_save)
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._toast(f"Could not save project: {error}")

    def _write_project(self, path: Path, after_save=None) -> None:
        if self._saving or self._scan_busy:
            self._toast("Wait for the current project operation to finish.")
            return
        project = self._project_from_ui()
        self.history.commit(project)
        self._saving = True
        self._refresh_document_state()
        try:
            threading.Thread(target=self._save_project_worker,
                             args=(path, project, tuple(self.sequences), after_save), daemon=True).start()
        except RuntimeError as error:
            self._project_write_done(path, project, after_save, str(error))

    def _save_project_worker(self, path, project, sequences, after_save) -> None:
        error = None
        try:
            _validate_source_crops(project, sequences)
            save_project(project, path)
        except Exception as failure:
            error = str(failure)
        GLib.idle_add(self._project_write_done, path, project, after_save, error)

    def _project_write_done(self, path, project, after_save, error) -> bool:
        self._saving = False
        if error is None:
            self.project_path = path
            self.saved_project = project
            self._toast(f"Saved {path.name}.")
        else:
            self._toast(f"Could not save project: {error}")
        self._refresh_document_state()
        if after_save and error is None:
            self._guard_edits(after_save)
        return False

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
            "save-project": (dirty or self.project_path is None) and not self._scan_busy and not self._saving,
            "save-as": not self._scan_busy and not self._saving,
            "new-project": not self._saving,
            "open-project": not self._saving,
            "undo": self.history.can_undo and not self._scan_busy and not self._saving,
            "redo": self.history.can_redo and not self._scan_busy and not self._saving,
        }.items():
            action = self.lookup_action(name)
            if action:
                action.set_enabled(enabled)

    def _refresh_control_sensitivity(self) -> None:
        if hasattr(self, "order_model"): self._refresh_sequence_order()
        if hasattr(self, "export_presets"):
            self._sync_export_preset()
        if hasattr(self, "export_profile"):
            self._refresh_delivery()
        if not hasattr(self, "crop_enabled"):
            return
        included_count = self.export_selection.get_selection().get_size()
        self.clip_picker.set_sensitive(included_count > 0)
        self.selection_summary.set_label(f"{included_count} sequences checked for export")
        has_source = self.preview_pixbuf is not None
        self.crop_enabled.set_sensitive(has_source)
        self.crop_presets.set_sensitive(has_source)
        for widget in (self.crop_x, self.crop_y, self.crop_width, self.crop_height):
            widget.set_sensitive(has_source and self.crop_enabled.get_active())
        self.retime_speed.set_sensitive(self.retime_enabled.get_active())
        self.retime_preset.set_sensitive(self.retime_enabled.get_active())

    def _preview_sequence(self) -> Sequence | None:
        index = self._sequence_indices.get(self.active_ref)
        return self.sequences[index] if index is not None else None

    def _update_preview(self) -> None:
        if self._applying_project:
            return
        sequence = self._preview_sequence()
        ref = SequenceRef.of(sequence) if sequence else None
        if self._strip_ref != ref:
            self._strip_ref = ref
            for path, areas in list(self._thumbnail_pending.items()):
                areas.discard(self.filmstrip)
                if not areas:
                    del self._thumbnail_pending[path]
            if self._thumbnail_active:
                self._thumbnail_active[2].discard(self.filmstrip)
        if not sequence:
            self.trim_editor.set_context(None, self._settings())
            self.retime_editor.set_context(None, self._settings())
            self.deflicker_editor.set_context(None, self._settings())
            self.timing_info.set_label("")
            self._cancel_still_preview()
            self.preview_label.set_label("Choose a sequence to preview")
            self.sequence_name.set_label("Choose a sequence")
            self.sequence_range.set_label("")
            for value in self.detail_values:
                value.set_label("—")
            self.source_dimensions.set_label("")
            self.output_dimensions.set_label("")
            self.preview_pixbuf = None
            self._preview_size = None
            self._preview_path = None
            self._preview_sig = None
            self._preview_frames = []
            self._preview_timing = None
            self._redraw_viewers()
            self.preview_slider.set_range(0, 1)
            self.preview_slider.set_value(0)
            return
        settings = self._settings()
        self.deflicker_editor.set_context(sequence, settings)
        if self.tabs["Timing"].get_active():
            self.timing_info.set_label(f"{sequence.frame_count:,} source frames  ·  {settings.input_fps:g} fps")
            if self.trim_tool.get_active(): self.trim_editor.set_context(sequence, settings)
            elif self.retime_tool.get_active(): self.retime_editor.set_context(sequence, settings)
        self._resolve_preview(sequence, settings)
        frames = self._preview_frames
        count = self._preview_count()
        self._preview_index = max(0, min(self._preview_index, count - 1))
        index = self._source_preview_index(self._preview_index)
        if self._preview_timing is not None:
            self.preview_label.set_label(
                f"Output frame {self._preview_index + 1} of {count}   ·   "
                f"Source frame {index + 1} of {len(frames)}   ·   {self._preview_timing.duration:.2f} s")
        else:
            self.preview_label.set_label(f"{frames[index].name}   ·   source frame {index + 1} of {count}")
        if self._wants_exposure() and not self.deflicker_editor.ready:
            self.preview_pixbuf = None
            self.preview_label.set_label(self.deflicker_editor.status.get_text())
        elif self._preview_path != frames[index]:
            self._request_still_preview(frames[index])
        if self.preview_pixbuf is None and not (self._wants_exposure() and not self.deflicker_editor.ready):
            self.preview_label.set_label(self._still_error or "Loading preview…")
        if self.preview_pixbuf and self.tabs["Sequences"].get_active():
            path = frames[index]
            size = f"{self._preview_file_bytes / (1024 * 1024):.1f} MiB" if self._preview_file_bytes is not None else "—"
            self.sequence_name.set_label(sequence.frames[0].stem)
            self.sequence_range.set_label(f"{sequence.frames[0].stem} – {sequence.frames[-1].stem}   ·   "
                                          f"{count / max(settings.input_fps, 1):.2f} s at {settings.input_fps:g} fps")
            for value, text in zip(self.detail_values, (path.suffix[1:].upper(), size.strip(" ·"),
                                   f"{self._preview_size[0]} × {self._preview_size[1]} px")):
                value.set_label(text)
            self.preview_label.set_label(f"{path.name}                    Frame {index + 1:03d} / {count}")
        if not (self._playback_cache is not None and self._still_runner and self._thumbnail_active is None):
            self._redraw_viewers()
        self.preview_slider.set_range(0, max(count - 1, 0))
        if int(self.preview_slider.get_value()) != self._preview_index:
            self.preview_slider.set_value(self._preview_index)

    def _cancel_still_preview(self) -> None:
        self._play_ready = self._play_requested_index = None
        self._still_generation += 1
        self._still_pending = None
        self._preview_path = None
        if self._still_runner:
            self._still_runner.cancel()

    def _request_still_preview(self, path: Path, play_index=None) -> None:
        previous_path = self._preview_path
        self._cancel_still_preview()
        if play_index is not None:
            self._preview_path = previous_path
            self._play_requested_index = play_index
        else:
            self._preview_path = path
            self._drag = None
            cache = getattr(self, '_playback_cache', None)
            if cache is None or cache.index_of(path) is None:
                self.preview_pixbuf = None
                self._preview_size = None
            self._preview_file_bytes = None
        self._still_error = None
        self._still_pending = (self._still_generation, path)
        self._start_still_preview()

    def _start_still_preview(self) -> None:
        if getattr(self, '_closed', False):
            return
        if getattr(self, '_rendering', False) and not self._playing:
            return
        if self._still_runner:
            return
        if self._still_pending is None:
            if getattr(self, '_playback_pending', None) is not None:
                self._start_playback_prepare()
                return
            self._start_thumbnail()
            return
        generation, path = self._still_pending
        self._still_pending = None
        runner = self._still_runner = FFmpegRunner()
        try:
            self._submit_image_work(self._still_preview_worker, generation, path, runner, self._current_exposure())
        except RuntimeError as error:
            self._still_preview_done(generation, None, None, str(error))

    def _submit_image_work(self, callback, *args):
        # Reuse the image-loading thread so per-thread allocator arenas do not grow each pass.
        if self._image_executor is None:
            self._image_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="image-preview")
        try:
            return self._image_executor.submit(callback, *args)
        except RuntimeError:
            # A failed thread start can leave its job queued inside the executor.
            self._image_executor.shutdown(wait=False, cancel_futures=True)
            self._image_executor = None
            raise

    def _load_still(self, path: Path, runner: FFmpegRunner, max_size: int, exposure=None):
        pixbuf = size = error = None
        try:
            cache = getattr(self, '_playback_cache', None)
            index = cache.index_of(path) if cache is not None and max_size == 1280 and getattr(cache, "exposure", None) is exposure else None
            if index is not None:
                data = GLib.Bytes.new(cache.read(index))
                pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8,
                                                       cache.width, cache.height, cache.width * 3)
                return pixbuf, cache.source_size, None
            folder = self._preview_cache_root() / "stills"
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="still-", dir=folder) as temporary:
                output = Path(temporary) / "frame.png"
                logs = []
                command = still_preview_command(path, output, max_size)
                if exposure is not None:
                    offset = exposure.index_of(path)
                    if offset is None: raise ValueError("Frame is outside the exposure analysis")
                    command = with_exposure(command, exposure.curve, start=offset)
                with DECODE_LOCK:
                    code = runner.run(command, on_log=logs.append)
                if code:
                    lines = "\n".join(logs).splitlines()
                    raise ValueError(lines[-1][-400:] if lines else "Preview cancelled")
                dimensions = re.search(r"source_size=(\d+)x(\d+)", "\n".join(logs))
                if not dimensions:
                    raise ValueError("Preview worker did not report source dimensions")
                size = tuple(map(int, dimensions.groups()))
                _, width, height = GdkPixbuf.Pixbuf.get_file_info(str(output))
                if not 2 <= width <= max_size or not 2 <= height <= max_size:
                    raise ValueError("Preview worker exceeded image size limit")
                pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(output))
        except Exception as failure:
            error = str(failure)
        return pixbuf, size, error

    def _still_preview_worker(self, generation: int, path: Path, runner: FFmpegRunner, exposure=None) -> None:
        result = self._load_still(path, runner, 1280, exposure) if exposure is not None else self._load_still(path, runner, 1280)
        try:
            file_bytes = path.stat().st_size
        except OSError:
            file_bytes = None
        GLib.idle_add(self._still_preview_done, generation, *result, file_bytes)

    def _still_preview_done(self, generation, pixbuf, size, error, file_bytes=None) -> bool:
        self._still_runner = None
        if generation == self._still_generation:
            if error is None and getattr(self, '_play_requested_index', None) is not None and self._playing:
                self._play_ready = (generation, self._play_requested_index, pixbuf, size, file_bytes)
                self._play_requested_index = None
                return False
            self.preview_pixbuf = pixbuf
            self._preview_file_bytes = file_bytes
            self._preview_size = size if pixbuf is not None else None
            self.deflicker_editor.sync_region()
            self._still_error = f"Preview unavailable: {error}" if error else None
            if error and getattr(self, '_playing', False):
                self._clear_playback()
            self._update_preview()
            self._refresh_control_sensitivity()
        self._start_still_preview()
        return False

    def _stop_image_previews(self) -> None:
        if hasattr(self, "trim_editor"): self.trim_editor.cancel()
        self._preview_texture = self._texture_pixbuf = None
        self._framing_overlay = self._framing_overlay_key = None
        if hasattr(self, '_playback_cache'):
            self._clear_playback()
        self._thumbnail_generation += 1
        self._thumbnail_cache.clear()
        self._thumbnail_pending.clear()
        self._thumbnail_areas.clear()
        self._cancel_still_preview()
        if hasattr(self, "deflicker_editor"): self.deflicker_editor.cancel(clear=True)

    @staticmethod
    def _thumbnail_visible(area) -> bool:
        if not area.get_mapped():
            return False
        viewport = area.get_ancestor(Gtk.ScrolledWindow)
        if viewport is None:
            return True
        valid, bounds = area.compute_bounds(viewport)
        return (valid and bounds.get_y() < viewport.get_height() and bounds.get_y() + bounds.get_height() > 0
                and bounds.get_x() < viewport.get_width() and bounds.get_x() + bounds.get_width() > 0)

    def _redraw_visible_thumbnails(self, *_args) -> None:
        # GridView has a bounded pool; redraw after its scroll allocation, not using the old coordinates.
        for area in self._thumbnail_areas:
            area.queue_draw()

    def _get_thumbnail(self, area, path: Path):
        if not self._thumbnail_visible(area):
            return None
        if path in self._thumbnail_cache:
            self._thumbnail_cache.move_to_end(path)
            pixbuf, error = self._thumbnail_cache[path]
            area.set_tooltip_text(f"Preview unavailable: {error}" if error else None)
            return pixbuf
        area.set_tooltip_text("Loading preview…")
        if self._thumbnail_active and self._thumbnail_active[:2] == (self._thumbnail_generation, path):
            self._thumbnail_active[2].add(area)
        else:
            self._thumbnail_pending.setdefault(path, set()).add(area)
        self._start_still_preview()
        return None

    def _start_thumbnail(self) -> None:
        if getattr(self, '_playing', False):
            return
        while self._thumbnail_pending:
            path, areas = self._thumbnail_pending.popitem(last=False)
            areas = {area for area in areas if self._thumbnail_visible(area)}
            if not areas:
                continue
            generation = self._thumbnail_generation
            self._thumbnail_active = (generation, path, areas)
            runner = self._still_runner = FFmpegRunner()
            args = (generation, self._still_generation, path, areas, runner)
            try:
                self._submit_image_work(self._thumbnail_worker, *args)
            except RuntimeError as error:
                # Finish on the next GTK iteration so a failed thread cannot recurse through the queue.
                GLib.idle_add(self._thumbnail_done, *args[:-1], None, str(error))
            return

    def _thumbnail_worker(self, generation, still_generation, path, areas, runner) -> None:
        pixbuf, _, error = self._load_still(path, runner, 220)
        GLib.idle_add(self._thumbnail_done, generation, still_generation, path, areas, pixbuf, error)

    def _thumbnail_done(self, generation, still_generation, path, areas, pixbuf, error) -> bool:
        self._still_runner = None
        self._thumbnail_active = None
        if generation == self._thumbnail_generation:
            if still_generation != self._still_generation:
                self._thumbnail_pending.setdefault(path, set()).update(areas)
            else:
                self._thumbnail_cache[path] = (pixbuf, error)
                # 128 RGB/RGBA thumbnails at <=220² consume at most 24 MiB of pixel storage.
                while len(self._thumbnail_cache) > 128:
                    self._thumbnail_cache.popitem(last=False)
                for area in areas:
                    area.queue_draw()
        self._start_still_preview()
        return False

    def _deflicker_visible(self):
        return self.tabs['Timing'].get_active() and self.deflicker_tool.get_active()

    def _wants_exposure(self):
        return (self.tabs['Timing'].get_active() and not self.trim_tool.get_active()
                and self._deflicker_enabled and self._deflicker_strength > 0
                and (not self.deflicker_tool.get_active() or self.deflicker_editor.compare.get_active()))

    def _current_exposure(self):
        return self.deflicker_editor.session if self._wants_exposure() and self.deflicker_editor.ready else None

    def _resolve_preview(self, sequence: Sequence, settings: RenderSettings) -> None:
        timing = TimingMap(settings, sequence.frame_count) if self.tabs["Timing"].get_active() else None
        exposure = self._current_exposure()
        exposure_key = self.deflicker_editor._result_key if exposure is not None else None
        sig = (SequenceRef.of(sequence), sequence.frame_count, timing, exposure_key)
        if self._preview_sig == sig:
            return
        self.play_button.set_active(False)
        self._cancel_still_preview()
        if self._preview_sig is not None:
            previous = self._preview_sig[2]
            before = (previous.settings.trim_start, previous.last_source) if previous else (0, self._preview_sig[1] - 1)
            after = (timing.settings.trim_start, timing.last_source) if timing else (0, sequence.frame_count - 1)
            if self._preview_sig[0] != sig[0] or before != after or self._preview_sig[3:] != sig[3:]:
                self._clear_playback()
        self._preview_sig = sig
        self._preview_frames = sequence.frames
        self._preview_timing = timing
        if self._playback_cache is not None:
            self._playback_cache.timing = timing

    def _preview_count(self) -> int:
        return self._preview_timing.output_frames if self._preview_timing else len(self._preview_frames)

    def _preview_cache_root(self) -> Path:
        return Path(GLib.get_user_cache_dir()) / "timelapse-maker" / "previews"

    def _preview_to_start(self) -> None:
        count = self._preview_count()
        if not count:
            return
        self._preview_index = 0
        self._update_preview()

    @staticmethod
    def _draw_thumbnail(ctx, width: int, height: int, pixbuf) -> None:
        if pixbuf is None:
            ctx.set_source_rgb(0.12, 0.13, 0.13)
            ctx.paint()
            return
        ctx.save()
        scale = max(width / pixbuf.get_width(), height / pixbuf.get_height())
        ctx.translate((width - pixbuf.get_width() * scale) / 2, (height - pixbuf.get_height() * scale) / 2)
        ctx.scale(scale, scale)
        Gdk.cairo_set_source_pixbuf(ctx, pixbuf, 0, 0)
        ctx.paint()
        ctx.restore()

    def _draw_filmstrip(self, _area, ctx, width: int, height: int) -> None:
        sequence = self._preview_sequence()
        if not sequence:
            return
        cell = width / 8
        for index in range(8):
            frame = sequence.frames[self._source_preview_index(round(index * (self._preview_count() - 1) / 7))]
            pixbuf = self._get_thumbnail(_area, frame)
            ctx.save()
            ctx.rectangle(index * cell, 0, cell - 2, height)
            ctx.clip()
            ctx.translate(index * cell, 0)
            self._draw_thumbnail(ctx, cell, height, pixbuf)
            ctx.restore()
        ctx.set_source_rgb(0.77, 0.93, 0.57)
        ctx.set_line_width(2)
        x = self._preview_index / max(1, self._preview_count() - 1) * (width - 2) + 1
        ctx.move_to(x, 0)
        ctx.line_to(x, height)
        ctx.stroke()

    def _redraw_viewers(self) -> None:
        if hasattr(self, "export_preview") and self.tabs["Export"].get_active():
            self.export_preview.queue_draw()
            self.export_preview_note.set_label((self._preview_path.name + " · Framing only; final corrections are applied during export") if self._preview_path else "Select a sequence in Framing to review it here.")
        self.preview_area.queue_draw()
        if hasattr(self, "filmstrip"):
            self.filmstrip.queue_draw()
        if hasattr(self, "output_area"):
            self.output_area.queue_draw()
            pixbuf = self.preview_pixbuf
            if pixbuf:
                self.source_dimensions.set_label(f"{self._preview_size[0]} × {self._preview_size[1]} px")
                rect = self._crop_rect()
                w, h = rect[2:] if rect else self._preview_size
                self.output_dimensions.set_label(f"{w} × {h} px · Manual preview")
            else:
                self.source_dimensions.set_label("")
                self.output_dimensions.set_label("")

    def _crop_rect(self) -> Rect | None:
        if self.preview_pixbuf is None or not self.crop_enabled.get_active():
            return None
        crop = Crop.of(self._settings())
        w, h = crop.crop_width, crop.crop_height
        if (w and h and w >= 2 and h >= 2 and crop.crop_x + w <= self._preview_size[0]
                and crop.crop_y + h <= self._preview_size[1]):
            return crop.crop_x, crop.crop_y, w, h
        return None

    def _set_crop(self, rect: Rect) -> None:
        self._applying_project = True
        try:
            x, y, w, h = rect
            self.crop_x.set_value(x)
            self.crop_y.set_value(y)
            self.crop_width.set_text(str(w))
            self.crop_height.set_text(str(h))
            self.crop_enabled.set_active(True)
        finally:
            self._applying_project = False
        self._refresh_control_sensitivity()
        self._redraw_viewers()

    def _preset_crop(self, rw: int, rh: int) -> None:
        if self.preview_pixbuf is None:
            return
        w, h = self._preview_size
        unit = min(w // rw, h // rh)
        if unit % 2 and unit > 1:
            unit -= 1
        if not unit or min(unit * rw, unit * rh) < 2:
            self._toast("This frame is too small for that preset.")
            return
        cw, ch = unit * rw, unit * rh
        self._set_crop(((w - cw) // 2, (h - ch) // 2, cw, ch))
        self._commit_project_from_ui()

    def _crop_begin(self, _gesture, sx: float, sy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._begin(_gesture, sx, sy)
        self._drag = None
        if not self.tabs["Framing"].get_active() or self.preview_pixbuf is None:
            return
        bounds = self._preview_size
        ox, oy, scale = fit_image(self.preview_area.get_width(), self.preview_area.get_height(), *bounds)
        oy = 0
        if min(bounds) < 2 or scale <= 0:
            return
        x, y = round((sx - ox) / scale), round((sy - oy) / scale)
        if 0 <= x <= bounds[0] and 0 <= y <= bounds[1]:
            rect = self._crop_rect()
            self._drag = hit_test(rect, x, y, 8 / scale), rect, (x, y), bounds, scale
            self.play_button.set_active(False)

    def _crop_update(self, _gesture, dx: float, dy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._move(_gesture, dx, dy)
        if self._drag is None or (abs(dx) < 1 and abs(dy) < 1):
            return
        mode, rect, start, bounds, scale = self._drag
        end = start[0] + round(dx / scale), start[1] + round(dy / scale)
        left, top, w, h = drag_rect(mode, rect, start, end, bounds)
        # Even dimensions work at original size with the default H.264 encoder.
        if mode != "move":
            if mode != "draw" and "w" in mode:
                left += w % 2
            if "n" in mode:
                top += h % 2
            w, h = w - w % 2, h - h % 2
        self._set_crop((left, top, w, h))

    def _crop_end(self, gesture, dx: float, dy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._end(gesture, dx, dy)
        if self._drag is not None:
            self._crop_update(gesture, dx, dy)
            self._drag = None
            self._commit_project_from_ui()

    def _snapshot_preview(self, area, snapshot, width, height):
        bounds = Graphene.Rect().init(0, 0, width, height)
        background = Gdk.RGBA(); background.parse('#141414')
        snapshot.append_color(background, bounds)
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            self._preview_texture = self._texture_pixbuf = None
            return
        if self._texture_pixbuf is not pixbuf:
            pixel_format = Gdk.MemoryFormat.R8G8B8A8 if pixbuf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
            self._preview_texture = Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(),
                                                        pixel_format, pixbuf.read_pixel_bytes(), pixbuf.get_rowstride())
            self._texture_pixbuf = pixbuf
        image_width, image_height = self._preview_size
        framing = self.tabs['Framing'].get_active()
        source = self.tabs['Sequences'].get_active() or (framing and area is self.preview_area) or self._deflicker_visible()
        rect = self._crop_rect()
        ox, oy, rw, rh = (0, 0, image_width, image_height) if source or rect is None else rect
        x, y, scale = fit_image(width, height, rw, rh)
        if framing:
            y = 0
        snapshot.push_clip(Graphene.Rect().init(x, y, rw * scale, rh * scale))
        snapshot.append_texture(self._preview_texture, Graphene.Rect().init(
            x - ox * scale, y - oy * scale, image_width * scale, image_height * scale))
        snapshot.pop()
        if framing and source and rect:
            key = (width, height, self._preview_size, rect)
            if self._framing_overlay_key != key:
                overlay = Gtk.Snapshot()
                self._draw_preview(area, overlay.append_cairo(bounds), width, height)
                self._framing_overlay = overlay.to_node()
                self._framing_overlay_key = key
            snapshot.append_node(self._framing_overlay)
        elif self.tabs['Timing'].get_active():
            self._draw_preview(area, snapshot.append_cairo(bounds), width, height)

    def _draw_preview(self, _area, ctx: object, width: int, height: int) -> None:
        now = GLib.get_monotonic_time()
        self._draw_times.append(now)
        while self._draw_times and self._draw_times[0] < now - 1_000_000:
            self._draw_times.popleft()
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            return
        image_width, image_height = self._preview_size
        if image_width <= 0 or image_height <= 0:
            return
        framing = self.tabs["Framing"].get_active()
        source = self.tabs["Sequences"].get_active() or (framing and _area is self.preview_area) or self._deflicker_visible()
        rect = self._crop_rect()
        ox, oy, region_w, region_h = (0, 0, image_width, image_height) if source or rect is None else rect
        offset_x, offset_y, scale = fit_image(width, height, region_w, region_h)
        if framing:
            offset_y = 0
        if framing and source and rect:
            x, y, w, h = rect
            x, y = offset_x + x * scale, offset_y + y * scale
            w, h = w * scale, h * scale
            ctx.set_source_rgba(0, 0, 0, 0.48)
            ctx.rectangle(offset_x, offset_y, region_w * scale, region_h * scale)
            ctx.rectangle(x, y + h, w, -h)
            ctx.fill()
            ctx.set_source_rgb(0.77, 0.93, 0.57)
            ctx.set_line_width(1.5)
            ctx.rectangle(x, y, w, h)
            ctx.stroke()
            ctx.set_source_rgba(0.85, 0.93, 0.8, 0.4)
            ctx.set_line_width(1)
            for fraction in (1 / 3, 2 / 3):
                ctx.move_to(x + w * fraction, y)
                ctx.line_to(x + w * fraction, y + h)
                ctx.move_to(x, y + h * fraction)
                ctx.line_to(x + w, y + h * fraction)
            ctx.stroke()
            ctx.set_source_rgb(0.77, 0.93, 0.57)
            for px in (x, x + w):
                for py in (y, y + h):
                    ctx.rectangle(px - 3, py - 3, 6, 6)
            ctx.fill()
        if self._deflicker_visible(): self.deflicker_editor.draw_region(ctx, width, height)
        if self.tabs["Timing"].get_active() and _settings_get_bool(self.settings_store, "show-canvas-overlay", True):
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
            if self._playback_building or self._playback_pending is not None:
                self.play_button.set_active(False)
            self._preview_index = value
            self._update_preview()

    def _step_preview(self, direction: int) -> None:
        count = self._preview_count()
        if not count:
            return
        self._preview_index = (self._preview_index + direction) % count
        self._update_preview()

    def _toggle_preview_playback(self) -> None:
        self._playback_generation += 1
        if self._play_source is not None:
            self.remove_tick_callback(self._play_source)
            self._play_source = None
        self._playing = self.play_button.get_active()
        self.play_button.set_icon_name("media-playback-pause-symbolic" if self._playing else "media-playback-start-symbolic")
        if self._playing:
            if self._rendering:
                self.play_button.set_active(False)
                self._toast("Playback is unavailable while exporting.")
                return
            if self._wants_exposure() and not self.deflicker_editor.ready:
                self.play_button.set_active(False)
                self._toast("Wait for Deflicker analysis before corrected playback.")
                return
            sequence = self._playback_sequence()
            if sequence is None:
                self.play_button.set_active(False)
                return
            if self._playback_cache is None:
                self._playback_pending = sequence
                self._play_wait_label = self.preview_label.get_text()
                self.preview_label.set_label('Preparing playback…')
                if self._still_runner and self._thumbnail_active:
                    self._still_runner.cancel()
                self._start_still_preview()
            self._play_next = GLib.get_monotonic_time()
            self._play_source = self.add_tick_callback(self._play_preview_tick)
        else:
            if self._play_wait_label is not None:
                self.preview_label.set_label(self._play_wait_label)
                self._play_wait_label = None
            if self._play_ready is not None or self._play_requested_index is not None:
                self._cancel_still_preview()
                self._preview_path = self._preview_frames[self._source_preview_index(self._preview_index)]
            self._playback_pending = None
            if self._playback_building and self._still_runner:
                self._still_runner.cancel()
            self._start_still_preview()

    def _source_preview_index(self, index):
        return self._preview_timing.source_index(index) if self._preview_timing else index

    def _queue_playback_frame(self):
        if self._play_ready is not None or self._still_runner or not self._preview_frames:
            return
        index = (self._preview_index + 1) % self._preview_count()
        self._request_still_preview(self._preview_frames[self._source_preview_index(index)], play_index=index)

    def _present_playback_frame(self):
        _generation, self._preview_index, self.preview_pixbuf, self._preview_size, self._preview_file_bytes = self._play_ready
        self._play_ready = None
        self._play_wait_label = None
        self._preview_path = self._preview_frames[self._source_preview_index(self._preview_index)]
        self._update_preview()
        self._queue_playback_frame()

    def _play_preview_tick(self, _widget=None, clock=None) -> bool:
        if not self._playing:
            self._play_source = None
            return False
        if self._playback_pending is not None or self._playback_building:
            return True
        now = clock.get_frame_time() if clock is not None else GLib.get_monotonic_time()
        if self._playback_cache is not None:
            self._queue_playback_frame()
            if self._play_ready is None:
                if now - self._play_next > 200_000:
                    if self._play_wait_label is None:
                        self._play_wait_label = self.preview_label.get_text()
                    self.preview_label.set_label('Buffering playback…')
                return True
        elif self._still_runner and self._thumbnail_active is None:
            return True
        if now < self._play_next:
            return True
        fps = self.output_fps.get_value() if self.tabs["Timing"].get_active() else self.input_fps.get_value()
        interval = 1_000_000 / max(fps, 1)
        # Missed deadlines restart cadence; do not burst frames to catch up after buffering.
        self._play_next = self._play_next + interval if now - self._play_next < interval else now + interval
        if self._playback_cache is not None:
            self._present_playback_frame()
        else:
            self._step_preview(1)
        return True

    def _clear_playback(self):
        self.play_button.set_active(False)
        self._playback_pending = None
        cache, self._playback_cache = self._playback_cache, None
        if cache is not None:
            cache.cancel()
            self._discard_playback_cache(cache)

    def _discard_playback_cache(self, cache):
        if self._image_executor is not None:
            try:
                self._playback_closing += 1
                future = self._submit_image_work(cache.close)
                future.add_done_callback(lambda done: GLib.idle_add(self._playback_cache_closed, done))
                return
            except RuntimeError:
                self._playback_closing -= 1
        cache.close()  # After shutdown/start failure there is no worker to own cleanup.

    def _playback_cache_closed(self, future):
        self._playback_closing -= 1
        try:
            future.result()
        except Exception as error:
            if self._pending_export is not None:
                self._cancel()
            self._toast(f"Cannot release playback resources: {error}")
        return False

    def _playback_sequence(self):
        sequence = self._preview_sequence()
        if sequence is not None and self._preview_timing is not None:
            return trimmed_sequence(sequence, self._preview_timing.settings)
        return sequence

    def _start_playback_prepare(self):
        sequence, self._playback_pending = self._playback_pending, None
        self._playback_building = True
        generation = (self._thumbnail_generation, self._playback_generation)
        try:
            runner = self._still_runner = playback_runner()
            self._submit_image_work(self._prepare_playback_worker, generation, sequence, runner,
                                    self._source_preview_index(self._preview_index) -
                                    (sequence.first_number - self._preview_sequence().first_number), self._preview_timing, self._current_exposure())
        except (RuntimeError, ValueError) as error:
            self._playback_prepared(generation, None, str(error))

    def _prepare_playback_worker(self, generation, sequence, runner, start_index, timing, exposure=None):
        cache = error = None
        try:
            cache = prepare_playback(sequence, self._preview_cache_root(), runner,
                                     lambda value, total: GLib.idle_add(self._playback_progress, generation, value, total),
                                     start_index=start_index, timing=timing, exposure=exposure)
        except Exception as failure:
            error = str(failure)
        GLib.idle_add(self._playback_prepared, generation, cache, error)

    def _playback_progress(self, generation, value, total):
        if generation == (self._thumbnail_generation, self._playback_generation) and self._playing and self._playback_building:
            self.preview_label.set_label(f'Preparing playback: {value} / {total} frames')
        return False

    def _playback_prepared(self, generation, cache, error):
        self._playback_building = False
        self._still_runner = None
        current = generation == (self._thumbnail_generation, self._playback_generation) and self._playing
        if current and cache is not None and cache.sequence == self._playback_sequence():
            cache.timing = self._preview_timing
            self._playback_cache = cache
            self._play_next = GLib.get_monotonic_time()
        else:
            if cache is not None:
                self._discard_playback_cache(cache)
            if current:
                self.play_button.set_active(False)
                self._toast(f'Cannot prepare playback: {error}')
        self._start_still_preview()
        return False

    def _render_finished(self, message: str = "Render queue finished.") -> bool:
        self._rendering = False
        self._pending_export = None
        self._cancel_requested = False
        self.runner = None
        if hasattr(self, "sequence_mode"):
            self.sequence_mode.set_sensitive(True)
            self._refresh_sequence_order()
        self.render_button.set_sensitive(True)
        self.play_button.set_sensitive(True)
        self.progress.set_text(message)
        if hasattr(self, "delivery_settings"):
            self._append_log(message)
            self.delivery_settings.set_sensitive(True)
            self.export_cancel.set_sensitive(False)
            self.current_progress.set_text(message)
            if "failed" in message.lower() or "cannot" in message.lower():
                self.log_expander.set_expanded(True)
            self._refresh_delivery()
        self._toast(message)
        self._start_still_preview()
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
        overlay.connect("toggled", lambda button: (_settings_set_bool(self.settings_store, "show-canvas-overlay", button.get_active()), self._redraw_viewers()))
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
                if entry is self.input_entry:
                    self._scan()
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
        self.progress.set_text(f"{value} / {total}" if total else "Rendering…")
        if total:
            self.progress.set_fraction(min(value / total, 1.0))
        return False

    def _append_log(self, message: str) -> bool:
        buffer = self.log.get_buffer()
        buffer.insert(buffer.get_end_iter(), f"{message}\n")
        if buffer.get_line_count() > 2000:
            _, end = buffer.get_iter_at_line(buffer.get_line_count() - 2000)
            buffer.delete(buffer.get_start_iter(), end)
            self.log_expander.set_label("Render log · last 2,000 lines")
        return False

    def _toast(self, message: str) -> bool:
        self.toast_overlay.add_toast(Adw.Toast(title=message))
        return False


def _validate_source_crops(project: Project, sequences: list[Sequence]) -> None:
    for seq in sequences:
        settings = project.settings_for(SequenceRef.of(seq))
        TimingMap(settings, seq.frame_count).output_frames
        validate_deflicker(settings)
        if settings.deflicker_region is not None:
            info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(seq.frames[0]))
            x, y, w, h = settings.deflicker_region
            if info and (x + w > width or y + h > height):
                raise ValueError(f"The reference area for {seq.frames[0].name} extends beyond its source frame.")
        if settings.crop_enabled and settings.crop_width and settings.crop_height:
            info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(seq.frames[0]))
            if info and (settings.crop_x + settings.crop_width > width or settings.crop_y + settings.crop_height > height):
                raise ValueError(f"The crop for {seq.frames[0].name} extends beyond its {width} × {height} frame.")


def _panel() -> Gtk.Box:
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=16,
                   margin_start=16, margin_end=16)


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
    if sys.platform.startswith("linux") and (not Gtk.init_check() or Gdk.Display.get_default() is None):
        print("Timelapse Maker requires a Wayland session on Linux. "
              "Log in to a Wayland desktop and remove any GDK_BACKEND=x11 override.", file=sys.stderr)
        return 1
    app = TimelapseMaker()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
