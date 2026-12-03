from __future__ import annotations

from collections import OrderedDict, deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path
import threading
import os
import re
import shutil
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
from gi.repository import Adw, GdkPixbuf, Gio, GLib, GObject, Graphene, Gtk, Pango
import locale
# GTK adopts the user locale; labels and project files use a decimal point, so number fields do too.
locale.setlocale(locale.LC_NUMERIC, "C")

from . import APP_ID, APP_NAME, VERSION
from .engine import CODECS, CODEC_FAMILIES, RETIME_PRESETS, RenderSettings, Sequence, TimingMap, retime_source_position, trimmed_sequence
from .framing import Rect, drag_rect, fit_image, hit_test, normalize_ratio, resize_rect
from .framing_pipeline import stage_settings, framing_domain
from .viewer import Viewport, visible_tiles
from .metadata import inspect_file
from .preview import preview_region_command
from .monitoring import get_cpu_usage, get_gpu_usage, get_memory_usage
from .native import still_preview_command
from .playback import DECODE_LOCK, prepare_playback
from .presets import (EXPORT_BUILTINS, apply_export_preset, export_values, import_legacy_presets,
                      list_export_presets, load_export_preset, preset_dir, remove_export_preset, restore_export_preset, save_export_preset)
from .crop_presets import (CROP_BUILTINS, apply_crop_preset, list_crop_presets, save_clip_crop_preset,
                           remove_crop_preset, restore_crop_preset)
from .project import Crop, PanZoom, Straighten, Warp, Project, SequenceRef, Timing
from .pan_zoom import pan_zoom_canvas, pan_zoom_rect, validate_pan_zoom
from .pan_zoom_ui import PanZoomEditor
from .straighten import straighten_matrix, validate_straighten
from .straighten_ui import StraightenEditor
from .warp import validate_warp
from .lens import validate_lens
from .lens_ui import LensEditor
from .project import Lens
from .warp_ui import WarpEditor
from .warp_preview import WarpPreview
from .operations import ProjectFile, ProjectSession, import_folder, project_from_editor, scan_project, missing_source_paths
from .relink import capture_sources, review_relink, apply_relink
from .relink_ui import present_relink_review
from .rendering import planned_outputs, render_project, validate_project_sources
from .runner import FFmpegRunner, playback_runner
from .preferences import store as preference_store, read_preferences, update_preferences
from .preferences_ui import PreferencesWindow
from .timing_ui import TrimEditor
from .timeline_ui import TimelineEditor
from .sequence_order_ui import OrderRow, SequenceOrderDrag
from .retime_ui import RetimeEditor
from .deflicker_ui import DeflickerEditor
from .export_ui import Choice, ChoiceButtons, PlannedFiles, FORMATS, CODEC_NAMES, PROFILES, codec_choices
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
        size = getattr(self, 'thumbnail_size', 220) if orientation == Gtk.Orientation.HORIZONTAL else getattr(self, 'thumbnail_height', round((for_size if for_size > 0 else 220) * 9 / 16))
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
    review: dict | None = None
    choices: dict | None = None
    revision: int | None = None
    session_id: str | None = None
    scope: object = None
    completion: object = None
    validate: object = None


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
        self.import_selection = Gtk.MultiSelection.new(self._catalog)
        self.import_selection.connect("selection-changed", self._import_selection_changed)
        self._import_confirmed = False
        self._framing_confirmation = None
        self._play_all = False
        self._syncing_play_all = False
        self._framing_clipboard = None
        self.export_selection = Gtk.MultiSelection.new(self._catalog)
        self.export_selection.connect("selection-changed", self._export_selection_changed)
        self.sequence_selection = Gtk.SingleSelection(model=self._catalog, autoselect=False, can_unselect=True)
        self.sequence_selection.connect("notify::selected", self._grid_selected)
        self._bound_cards = set()
        self.runner: FFmpegRunner | None = None
        self.project_path: Path | None = None
        self._project_file: ProjectFile | None = None
        self.history = ProjectSession()
        self.saved_project = self.history.current
        self._missing_paths: list[str] = []
        self._applying_project = False
        self._preview_index = 0
        self._preview_timing = None
        self._output_positions = {}
        self._trim_start, self._trim_end, self._hold_seconds = 0, None, 0.0
        self._hold_saved_seconds = 1.0
        self._retime_nodes = ()
        self._pan_zoom = PanZoom()
        self._straighten = Straighten()
        self._warp = Warp()
        self._lens = Lens()
        self._warp_preview = WarpPreview()
        self._warp_preview_before = WarpPreview()  # separate cache: the split view draws two pipelines per frame
        self._deflicker_enabled, self._deflicker_strength, self._deflicker_window, self._deflicker_region = False, .7, 25, None
        self.preview_pixbuf: GdkPixbuf.Pixbuf | None = None
        self._preview_texture = self._texture_pixbuf = None
        self._framing_overlay = self._framing_overlay_key = None
        self._preview_size: tuple[int, int] | None = None
        self._preview_file_bytes = None
        self._preview_metadata = None
        self._viewports = {}
        self._detail_runner = None
        self._detail_generation = 0
        self._detail_tiles = ()
        self._detail_key = None
        self._detail_timeout = None
        self._detail_error = None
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
        self._compare_hold = False
        self._deflicker_compare_saved = None
        self._guides = {"thirds": _settings_get_bool(self.settings_store, "guide-thirds", False),
                        "safe": _settings_get_bool(self.settings_store, "guide-safe-area", False), "aspect": None}
        self._split = 0.5
        self._build_actions()
        self._build_ui()
        self._preferences_window = None
        self._preferences_handler = self.settings_store.connect("changed", lambda *_: self._refresh_preferences()) if self.settings_store else None
        self._refresh_preferences()
        initial_project = self._project_from_ui()
        self.history = ProjectSession(initial_project)
        self.saved_project = initial_project
        self._refresh_document_state()
        self.connect("close-request", self._close_requested)
        self.connect("unrealize", lambda *_: self._stop_background_work())
        GLib.timeout_add_seconds(1, self._update_monitoring)
        self._start_gui_bridge()

    def _start_gui_bridge(self) -> None:
        self._gui_server = None
        if endpoint := os.environ.get("TIMELAPSE_GUI_SOCKET"):
            from .gui_bridge import GuiServer, scope_from_environment
            from .gui_control import GuiControl
            try:
                self._gui_server = GuiServer(endpoint, GuiControl(self), GLib.idle_add,
                                             scope=scope_from_environment()).start()
            except (OSError, ValueError, RuntimeError) as error:
                self._toast(f"GUI automation is unavailable: {error}")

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

        shortcuts = Gio.SimpleAction.new("shortcuts", None)
        shortcuts.connect("activate", lambda *_: self._show_shortcuts())
        self.add_action(shortcuts)
        app = self.get_application()
        if app is not None:
            for action, accels in (("win.new-project", ["<Primary>n"]), ("win.open-project", ["<Primary>o"]),
                                   ("win.save-project", ["<Primary>s"]), ("win.save-as", ["<Primary><Shift>s"]),
                                   ("win.undo", ["<Primary>z"]), ("win.redo", ["<Primary><Shift>z", "<Primary>y"]),
                                   ("win.preferences", ["<Primary>comma"]), ("win.shortcuts", ["<Primary>question"])):
                app.set_accels_for_action(action, accels)
        keys = Gtk.EventControllerKey()
        keys.connect("key-pressed", self._window_key)
        keys.connect("key-released", self._window_key_released)
        self.add_controller(keys)
        # A held key released elsewhere never reaches us; drop the hold when the window loses focus.
        self.connect("notify::is-active", lambda *_: None if self.is_active() else self._set_compare_hold(False))

    def _show_shortcuts(self) -> None:
        from .shortcuts_ui import build_shortcuts_window
        window = build_shortcuts_window(self)
        if hasattr(window, "present"):
            try: window.present(self)
            except TypeError: window.present()

    def _typing(self) -> bool:
        focus = self.get_focus()
        return isinstance(focus, (Gtk.Editable, Gtk.Text, Gtk.TextView))

    def _window_key(self, _controller, key, _code, state) -> bool:
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK) or self._typing():
            return False
        if key == Gdk.KEY_backslash:
            self._set_compare_hold(True); return True
        if key == Gdk.KEY_space and self.play_button.get_mapped() and self.play_button.get_sensitive():
            self.play_button.set_active(not self.play_button.get_active()); return True
        if key == Gdk.KEY_Home and self.play_button.get_mapped():
            self._preview_to_start(); return True
        if key in (Gdk.KEY_Left, Gdk.KEY_Right) and self.play_button.get_mapped() and self.play_button.get_sensitive():
            self._step_preview(-1 if key == Gdk.KEY_Left else 1); return True
        zoom = {Gdk.KEY_f: 'fit', Gdk.KEY_F: 'fit', Gdk.KEY_plus: 2, Gdk.KEY_equal: 2, Gdk.KEY_minus: .5, Gdk.KEY_1: 'actual'}
        if key in zoom and self._viewer_zoomable():
            areas = [self.preview_area] + ([self.output_area] if self.tabs['Framing'].get_active() and key != Gdk.KEY_1 else [])
            for area in areas: self._viewer_zoom(area, zoom[key])
            return True
        if key in (Gdk.KEY_i, Gdk.KEY_o) and self.tabs["Timing"].get_active() and self.trim_tool.get_active():
            timing = self._preview_timing
            if timing is None or not self._preview_count(): return False
            source = timing.source_index(min(self._preview_index, timing.output_frames - 1)) + 1
            (self.trim_editor.first if key == Gdk.KEY_i else self.trim_editor.last).set_value(source)
            return True
        return False

    def _window_key_released(self, _controller, key, _code, _state) -> None:
        if key == Gdk.KEY_backslash: self._set_compare_hold(False)

    def _comparing(self) -> bool:
        return self._compare_hold or (hasattr(self, "compare_button") and self.compare_button.get_active())

    def _set_compare_hold(self, active: bool) -> None:
        if self._compare_hold == active: return
        self._compare_hold = active
        self._compare_changed()

    def _compare_changed(self, *_args) -> None:
        comparing = self._comparing()
        if not comparing and self._deflicker_compare_saved is not None:
            # Restore the user's own "show correction" state even if the tool changed while holding.
            self.deflicker_editor.set_compare(self._deflicker_compare_saved)
            self._deflicker_compare_saved = None
        elif comparing and self._deflicker_visible() and self._deflicker_compare_saved is None:
            self._deflicker_compare_saved = self.deflicker_editor.compare.get_active()
            self.deflicker_editor.set_compare(False)  # Before = uncorrected source
        if hasattr(self, "output_heading"):
            self.output_heading.set_label("Before" if comparing and self.tabs["Framing"].get_active() else "Output")
        self._redraw_viewers()

    def _guides_changed(self, *_args) -> None:
        self._guides.update(thirds=self.guide_thirds.get_active(), safe=self.guide_safe.get_active())
        self._redraw_viewers()

    def _aspect_guide_changed(self, ratio) -> None:
        self._guides["aspect"] = ratio
        self._redraw_viewers()

    def _splitting(self) -> bool:
        return hasattr(self, "split_button") and self.split_button.get_active() and self.tabs["Framing"].get_active()

    def _split_drag_begin(self, gesture, x, _y) -> None:
        box = getattr(self, "_split_box", None)
        if not self._splitting() or box is None or abs(x - (box[0] + box[2] * self._split)) > 12:
            gesture.set_state(Gtk.EventSequenceState.DENIED); return
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._split_drag_x = x

    def _split_drag_update(self, _gesture, dx, _dy) -> None:
        box = getattr(self, "_split_box", None)
        if box is None or box[2] <= 0 or getattr(self, "_split_drag_x", None) is None: return
        self._split = min(1.0, max(0.0, (self._split_drag_x + dx - box[0]) / box[2]))
        self.output_area.queue_draw()

    def _paint_split(self, snapshot, area, settings, tool, x, y, w, h) -> None:
        """Draw the current tool's input left of the divider, fitted to the output frame."""
        self._split_box = (x, y, w, h)
        before = stage_settings(settings, tool, output=False)
        split_x = x + w * self._split
        snapshot.push_clip(Graphene.Rect().init(x, y, max(0.0, split_x - x), h))
        backdrop = Gdk.RGBA(); backdrop.parse('#141414')
        snapshot.append_color(backdrop, Graphene.Rect().init(x, y, w, h))
        try:  # the clip must always be popped, or the whole frame's snapshot is corrupted
            ox, oy, rw, rh = framing_domain(before, self._preview_size)
            bx, by, scale = fit_image(w, h, rw, rh); bx += x; by += y
            corrected = (before.lens_profile is not None or before.lens_manual_enabled or before.straighten_enabled
                         or before.warp_enabled or before.pan_zoom_enabled)
            if corrected:
                self._warp_preview_before.append(snapshot, area, self._preview_texture, before, self._preview_size,
                                                 straighten_matrix(before, self._preview_size), scale, scale,
                                                 bx - ox * scale, by - oy * scale,
                                                 pan_rect=self._output_rect() if before.pan_zoom_enabled else None)
            else:
                iw, ih = self._preview_size
                snapshot.append_texture(self._preview_texture, Graphene.Rect().init(bx - ox * scale, by - oy * scale, iw * scale, ih * scale))
        except (ValueError, RuntimeError, ZeroDivisionError):
            pass  # an invalid earlier stage leaves the left side empty; its own tool reports the problem
        finally:
            snapshot.pop()
        ctx = snapshot.append_cairo(Graphene.Rect().init(x - 12, y, w + 24, h))
        ctx.set_source_rgb(0.78, 0.94, 0.59); ctx.set_line_width(2)
        ctx.move_to(split_x, y); ctx.line_to(split_x, y + h); ctx.stroke()
        ctx.arc(split_x, y + h / 2, 7, 0, 6.2832); ctx.fill()
        ctx.select_font_face("Sans"); ctx.set_font_size(12)
        for text, tx in (("Before", x + 8), ("After", x + w - 8)):
            extents = ctx.text_extents(text)
            left = tx if text == "Before" else tx - extents.width
            ctx.set_source_rgba(0, 0, 0, 0.55); ctx.rectangle(left - 4, y + 6, extents.width + 8, extents.height + 8); ctx.fill()
            ctx.set_source_rgb(0.93, 0.93, 0.91); ctx.move_to(left, y + 10 + extents.height); ctx.show_text(text)

    def _draw_guides(self, ctx, x, y, w, h) -> None:
        if w <= 0 or h <= 0: return
        ctx.set_line_width(1)
        if self._guides.get("thirds"):
            ctx.set_source_rgba(0.93, 0.93, 0.91, 0.5)
            for f in (1 / 3, 2 / 3):
                gx, gy = round(x + w * f) + .5, round(y + h * f) + .5
                ctx.move_to(gx, y); ctx.line_to(gx, y + h)
                ctx.move_to(x, gy); ctx.line_to(x + w, gy)
            ctx.stroke()
        ratio = self._guides.get("aspect")
        if ratio:
            gw, gh = (h * ratio, h) if w / h > ratio else (w, w / ratio)
            gx, gy = x + (w - gw) / 2, y + (h - gh) / 2
            ctx.set_source_rgba(0, 0, 0, 0.45)
            ctx.rectangle(x, y, w, h); ctx.rectangle(gx + gw, gy, -gw, gh)  # even-odd: dim outside the frame
            ctx.set_fill_rule(1); ctx.fill(); ctx.set_fill_rule(0)
            ctx.set_source_rgb(0.78, 0.94, 0.59); ctx.rectangle(round(gx) + .5, round(gy) + .5, gw - 1, gh - 1); ctx.stroke()
        if self._guides.get("safe"):
            ctx.set_source_rgba(0.78, 0.94, 0.59, 0.7); ctx.set_dash([4, 4])
            for inset in (0.05, 0.1):  # 90% action safe, 80% title safe
                ctx.rectangle(round(x + w * inset) + .5, round(y + h * inset) + .5, w * (1 - 2 * inset), h * (1 - 2 * inset))
            ctx.stroke(); ctx.set_dash([])

    def _edit_dot_buttons(self):
        buttons = dict(self.framing_tool.buttons)
        buttons.update(trim=self.trim_tool, retime=self.retime_tool, deflicker=self.deflicker_tool)
        return buttons

    def _refresh_edit_dots(self, sequence, settings) -> None:
        from .timeline import edit_kinds
        kinds = edit_kinds(settings, frame_count=sequence.frame_count, size=self._preview_size) if sequence else frozenset()
        for kind, button in self._edit_dot_buttons().items():
            edited = kind in kinds
            (button.add_css_class if edited else button.remove_css_class)("edited")
            button.set_tooltip_text(f"{button.get_label()} · edited" if edited else None)

    def clear_preview_cache(self) -> None:
        """Remove cached preview files; stops playback first so no session reads a deleted file."""
        if self._rendering:
            self._toast("Wait for the export to finish before clearing the preview cache."); return
        self._clear_playback(); self._cancel_still_preview(); self._cancel_detail()
        self.deflicker_editor.cancel(clear=True); self.trim_editor.cancel()
        root = self._preview_cache_root()
        if not root.is_dir():
            self._toast("Preview cache is already empty."); return
        # Rename first so new previews start in a fresh folder while the old one is deleted in the background.
        trash = root.with_name(f"{root.name}.clearing-{os.getpid()}-{GLib.get_monotonic_time()}")
        try: root.rename(trash)
        except OSError as error:
            self._toast(f"Could not clear the preview cache: {error}"); return
        threading.Thread(target=shutil.rmtree, args=(trash,), kwargs={"ignore_errors": True}, daemon=True).start()
        self._toast("Preview cache cleared.")
        self._update_preview()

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
            navigation.append(tab)
        header.set_title_widget(navigation)
        header.set_centering_policy(Adw.CenteringPolicy.STRICT)
        self._toolbar_buttons = []
        for icon_name, action, tip in (
            ("preferences", "win.preferences", "Preferences"),
            ("save", "win.save-project", "Save project"),
        ):
            symbol = Gtk.Image.new_from_file(str(Path(__file__).with_name("icons") / f"{icon_name}.svg"))
            symbol.set_pixel_size(20)
            button = Gtk.Button(child=symbol, action_name=action, tooltip_text=tip, valign=Gtk.Align.CENTER)
            header.pack_end(button)
            self._toolbar_buttons.append((button, symbol, "Preferences" if icon_name == "preferences" else "Save"))
        menu = Gio.Menu()
        for label, action in (("New project", "new-project"), ("Open…", "open-project"), ("Save", "save-project"),
                              ("Save As…", "save-as"), ("Undo", "undo"), ("Redo", "redo"), ("About", "about")):
            menu.append(label, "win." + action)
        project_icon = Gtk.Image.new_from_file(str(Path(__file__).with_name("icons") / "project.svg"))
        project_icon.set_pixel_size(20)
        project_button = Gtk.MenuButton(child=project_icon, menu_model=menu, tooltip_text="Project menu",
                                        valign=Gtk.Align.CENTER)
        header.pack_end(project_button)
        self._toolbar_buttons.append((project_button, project_icon, "Project"))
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
        sequence_output = Gtk.Box(spacing=12, css_classes=["compact-toolbar"])
        sequence_output.append(Gtk.Label(label="Output"))
        self.sequence_mode = ChoiceButtons({'separate': 'One file per sequence', 'combined': 'Combined file'})
        self.sequence_mode.set_hexpand(False)
        self.sequence_mode.set_active_id('separate')
        self.sequence_mode.connect('changed', self._sequence_mode_changed)
        sequence_output.append(self.sequence_mode)
        self.order_model = Gio.ListStore.new(_CatalogItem)
        self.order_drag = SequenceOrderDrag(self._drop_order)
        order_factory = Gtk.SignalListItemFactory()
        order_factory.connect('setup', self._setup_order_row)
        order_factory.connect('bind', self._bind_order_row)
        order_factory.connect('unbind', self._unbind_card)
        self.order_selection = Gtk.SingleSelection(model=self.order_model, autoselect=False, can_unselect=True)
        self.order_selection.connect('notify::selected', self._order_selected)
        self.sequence_list = Gtk.ListView(model=self.order_selection, factory=order_factory,
            single_click_activate=True, css_classes=['sequence-order'])
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._order_key)
        self.sequence_list.add_controller(keys)
        self.order_button = self.sequence_list
        self.sequence_instructions = Gtk.Label(label="Select to inspect · Drag rows or use ↑ / ↓ to reorder", xalign=1,
            hexpand=True, ellipsize=3, css_classes=['dim-label'])
        self.sequence_instructions.set_tooltip_text('Select a sequence to inspect. Drag rows or use Up / Down to change their order. Per-sequence edits are kept in both output modes.')
        sequence_output.append(self.sequence_instructions)
        self.sequences_page.append(sequence_output)
        self.sequence_body = Gtk.Box(spacing=28, homogeneous=True, vexpand=True)
        self.sequences_page.append(self.sequence_body)
        sequences_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20, hexpand=True)
        sequences_page.set_size_request(420, -1)
        self.sequence_body.append(sequences_page)
        self.sequence_view = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, hexpand=True)
        self.sequence_body.append(self.sequence_view)
        self.sequence_name = Gtk.Label(xalign=0, ellipsize=3, css_classes=["section-title"])
        self.sequence_range = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label", "monospace"])
        self.sequence_view.append(self.sequence_name)
        self.sequence_view.append(self.sequence_range)
        self.framing_page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.framing_page.add_css_class("workspace-page")
        self.workspace.add_named(self.framing_page, "Framing")
        self.framing_header = Gtk.CenterBox(css_classes=["compact-toolbar"])
        self.framing_page.append(self.framing_header)
        self.framing_empty = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16,
            valign=Gtk.Align.CENTER, halign=Gtk.Align.CENTER, vexpand=True)
        self.framing_empty.append(Gtk.Label(label="Choose your output mode and sequence order in Sequences,\nthen click Open in Framing.", wrap=True, justify=Gtk.Justification.CENTER))
        back = Gtk.Button(label="Go to Sequences", halign=Gtk.Align.CENTER)
        back.connect('clicked', lambda *_: self.tabs['Sequences'].set_active(True))
        self.framing_empty.append(back)
        self.workspace.add_named(self.framing_empty, 'Framing setup')
        framing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, halign=Gtk.Align.FILL)
        timing = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["workspace-page"])
        self.workspace.add_named(timing, "Timing")
        self.timing_view = timing
        export = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True, css_classes=["workspace-page", "delivery-page"])
        self.workspace.add_named(export, "Export")

        self.input_entry = _entry("Image folder")
        self.output_entry = _entry("Output folder")
        if _settings_get_bool(self.settings_store, "restore-last-folders", True):
            self.input_entry.set_text(_settings_get_string(self.settings_store, "last-input-folder"))
            self.output_entry.set_text(_settings_get_string(self.settings_store, "last-output-folder"))
        browse_input = Gtk.Button(label="Choose folder…")
        browse_input.connect("clicked", lambda *_: self._choose_folder(self.input_entry))
        browse_output = Gtk.Button(label="Choose Output")
        browse_output.connect("clicked", lambda *_: self._choose_folder(self.output_entry))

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
        sample_tools = Gtk.Box(spacing=8)
        sample_tools.append(Gtk.Label(label="Sample frames", xalign=0, hexpand=True, css_classes=["section-title"]))
        for label, action in (("Select all", lambda: self.import_selection.select_all()),
                              ("Invert selection", self._invert_import_selection)):
            button = Gtk.Button(label=label)
            button.connect('clicked', lambda _, f=action: f())
            sample_tools.append(button)
        self.sample_view = ChoiceButtons({'grid': 'Thumbnails', 'list': 'List'})
        self.sample_view.set_css_classes(['linked'])
        self.sample_view.set_spacing(0)
        for key, icon, label in (
                ('grid', 'view-grid-symbolic', 'Thumbnail view'),
                ('list', 'view-list-symbolic', 'List view')):
            button = self.sample_view.buttons[key]
            button.set_icon_name(icon)
            button.set_tooltip_text(label)
            button.update_property([Gtk.AccessibleProperty.LABEL], [label])
        self.sample_view.set_active_id('grid')
        self.sample_view.connect('changed', lambda *_: self._update_sample_layout())
        sample_tools.append(self.sample_view)
        self.sample_size = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 140, 320, 20)
        self.sample_size.set_draw_value(False); self.sample_size.set_value(220)
        self.sample_size.set_size_request(110, -1)
        self.sample_size.set_tooltip_text('Thumbnail size')
        self.sample_size.update_property([Gtk.AccessibleProperty.LABEL], ['Thumbnail size'])
        self.sample_size.connect('value-changed', lambda *_: self._update_sample_layout())
        sample_tools.append(self.sample_size)
        self.sample_heading.append(sample_tools)
        self.sample_heading.append(Gtk.Label(label="Select the sequences to import, then click Review sequences.", xalign=0, css_classes=["dim-label"]))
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
        self.review.connect("clicked", lambda *_: self._confirm_import())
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
        sequence_scroll = Gtk.ScrolledWindow(child=self.sequence_list, vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        sequence_scroll.get_vadjustment().connect("value-changed", self._redraw_visible_thumbnails)
        sequences_page.append(sequence_scroll)
        sequence_footer = Gtk.Box(spacing=16, css_classes=["workspace-footer"])
        self.selection_summary = Gtk.Label(xalign=0, hexpand=True)
        sequence_footer.append(self.selection_summary)
        edit = Gtk.Button(label="Open in Framing", css_classes=["suggested-action"])
        edit.connect("clicked", lambda *_: self._open_in_framing())
        sequence_footer.append(edit)
        self.sequences_page.append(sequence_footer)
        self.clip_picker = Gtk.MenuButton(sensitive=False, tooltip_text="Choose a sequence to frame")
        self.clip_label = Gtk.Label(label="Choose sequence", ellipsize=3, max_width_chars=24, xalign=0, hexpand=True)
        chooser_face = Gtk.Box(spacing=8)
        chooser_face.append(self.clip_label)
        chooser_face.append(Gtk.Image(icon_name="pan-down-symbolic"))
        self.clip_picker.set_child(chooser_face)
        choices_factory = Gtk.SignalListItemFactory()
        choices_factory.connect("setup", lambda _factory, item: item.set_child(
            Gtk.Label(xalign=0, ellipsize=3, max_width_chars=60, margin_start=8, margin_end=8,
                      margin_top=8, margin_bottom=8)))
        choices_factory.connect("bind", self._bind_clip_choice)
        self._checked_filter = Gtk.CustomFilter.new(lambda item: self.export_selection.is_selected(self._sequence_indices.get(item.ref, Gtk.INVALID_LIST_POSITION)))
        self._checked_catalog = Gtk.FilterListModel(model=self._catalog, filter=self._checked_filter)
        self.clip_choices = Gtk.ListView(model=Gtk.NoSelection.new(self._checked_catalog), factory=choices_factory,
                                         single_click_activate=True)
        self.clip_choices.connect("activate", lambda _view, index: self._pick_clip(
            self._sequence_indices[self.clip_choices.get_model().get_item(index).ref]))
        self.clip_picker.set_popover(Gtk.Popover(child=Gtk.ScrolledWindow(child=self.clip_choices, propagate_natural_height=True,
                                                                         propagate_natural_width=True, max_content_height=360)))
        self.framing_header.set_start_widget(self.clip_picker)
        self.clip_picker.set_halign(Gtk.Align.CENTER)
        self.timing_header = Gtk.CenterBox(css_classes=["compact-toolbar"])
        self.timing_tools = Gtk.Box(spacing=8, css_classes=["timing-tools", "tool-tabs"])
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
        self.timing_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True)
        timing.append(Gtk.ScrolledWindow(child=self.timing_content, vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=220))
        self.retime_workspace = Gtk.Box(spacing=32, homogeneous=True, vexpand=True)
        self.timing_content.append(self.retime_workspace)
        heading = Gtk.Box(spacing=16)
        self.export_context = Gtk.Label(label="Select sequences to export", xalign=0, hexpand=True, css_classes=["dim-label"])
        heading.append(self.export_context)
        export.append(heading)
        export.append(Gtk.Separator())
        self.delivery_body = Gtk.Box(spacing=36, homogeneous=True, vexpand=True)
        export.append(self.delivery_body)
        self.delivery_left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True, vexpand=True)
        self.delivery_body.append(self.delivery_left)
        self.delivery_settings = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, hexpand=True)
        self.delivery_left.append(Gtk.ScrolledWindow(child=self.delivery_settings, vexpand=False,
            propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=160))
        self.delivery_settings.append(Gtk.Label(label="Video settings", xalign=0, css_classes=["section-title"]))
        self.delivery_review = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, hexpand=True)
        self.delivery_body.append(Gtk.ScrolledWindow(child=self.delivery_review, vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=220))
        preview_heading = Gtk.Box(spacing=12)
        preview_heading.append(Gtk.Label(label="Framing preview", xalign=0, hexpand=True, css_classes=["section-title"]))
        preview_heading.append(Gtk.Label(label="Current frame", css_classes=["dim-label"]))
        self.delivery_review.append(preview_heading)
        self.export_preview = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True,
                                          css_classes=["trim-preview"])
        self.export_preview.set_size_request(260, 240)
        self.delivery_review.append(self.export_preview)
        self.export_preview_note = Gtk.Label(label="Select a sequence in Framing to review it here.", xalign=0,
                                            wrap=True, css_classes=["dim-label"])
        self.delivery_review.append(self.export_preview_note)
        self.delivery_review.append(Gtk.Separator())
        self.delivery_review.append(Gtk.Label(label="Planned files", xalign=0, css_classes=["section-title"]))
        self.export_destination = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label"])
        self.delivery_review.append(self.export_destination)
        self.planned_files = PlannedFiles()
        self.planned_files.set_vexpand(False)
        self.planned_files.set_min_content_height(100)
        self.planned_files.set_max_content_height(150)
        self.planned_files.set_propagate_natural_height(True)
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
        self._crop_ratio = None
        self._selected_crop_preset = self._removed_crop_preset = None
        self._syncing_crop = self._draw_crop = False
        self.crop_enabled = Gtk.CheckButton(label="Apply crop", css_classes=["tool-enable"])
        self.crop_x = Gtk.SpinButton.new_with_range(0, 32768, 1)
        self.crop_y = Gtk.SpinButton.new_with_range(0, 32768, 1)
        for field in (self.crop_x, self.crop_y):
            child = field.get_first_child()
            while child:
                if isinstance(child, Gtk.Button):
                    child.set_visible(False)
                child = child.get_next_sibling()
        self.crop_width = _entry("Crop width")
        self.crop_height = _entry("Crop height")
        self.retime_enabled = Gtk.CheckButton(label="Apply retime", css_classes=["tool-enable"])
        self.retime_speed = Gtk.SpinButton.new_with_range(0.1, 8, 0.1)
        self.retime_speed.set_value(1)
        self.retime_preset = Gtk.ComboBoxText()
        for pid, (label, _f) in RETIME_PRESETS.items():
            self.retime_preset.append(pid, label)
        self.retime_preset.set_active_id("linear")
        for widget in (self.output_entry, self.basename_entry):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.custom_width, self.custom_height):
            widget.connect("changed", lambda *_: self._custom_size_changed())
        for widget, axis in ((self.crop_width, "width"), (self.crop_height, "height")):
            widget.connect("changed", lambda *_: self._commit_project_from_ui() if not self._crop_ratio else self._refresh_document_state())
            widget.connect("activate", lambda _w, axis=axis: self._crop_numeric(axis))
            focus = Gtk.EventControllerFocus()
            focus.connect("leave", lambda _c, axis=axis: self._crop_numeric(axis))
            widget.add_controller(focus)
        for widget in (self.codec_combo, self.scale_combo, self.retime_preset):
            widget.connect("changed", lambda *_: self._commit_project_from_ui())
        for widget in (self.input_fps, self.output_fps, self.crf, self.retime_speed):
            widget.connect("value-changed", lambda *_: self._commit_project_from_ui())
        for widget, axis in ((self.crop_x, 'x'), (self.crop_y, 'y')):
            widget.connect('value-changed', lambda _w, axis=axis: self._crop_numeric(axis))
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

        crop_actions = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        crop_actions.append(self.crop_enabled)
        self.crop_presets = Gtk.MenuButton(tooltip_text="Choose a crop preset")
        preset_face = Gtk.Box(spacing=8)
        self.crop_preset_label = Gtk.Label(label="Free crop", xalign=0, hexpand=True,
                                          ellipsize=Pango.EllipsizeMode.END, max_width_chars=24)
        preset_face.append(self.crop_preset_label)
        preset_face.append(Gtk.Image(icon_name="pan-down-symbolic"))
        self.crop_presets.set_child(preset_face)
        self.crop_preset_popover = Gtk.Popover()
        self.crop_preset_popover.connect('notify::visible', lambda p, _: self._refresh_crop_presets() if p.get_visible() else None)
        self.crop_presets.set_popover(self.crop_preset_popover)
        crop_actions.append(self.crop_presets)
        self.crop_lock = Gtk.CheckButton(label="Lock ratio", tooltip_text="Keep the crop's aspect ratio while resizing")
        self.crop_lock.connect('toggled', lambda *_: self._crop_lock_toggled())
        crop_actions.append(self.crop_lock)
        self.draw_crop_button = Gtk.Button(label="Draw crop")
        self.draw_crop_button.connect('clicked', lambda *_: self._begin_draw_crop())
        crop_actions.append(self.draw_crop_button)
        self.save_crop_button = Gtk.Button(label="Save preset…")
        self.save_crop_button.connect('clicked', lambda *_: self._edit_crop_preset())
        crop_actions.append(self.save_crop_button)
        self.framing_tool = ChoiceButtons({'lens': 'Lens Correction', 'crop': 'Crop', 'straighten': 'Straighten', 'pan_zoom': 'Pan & Zoom', 'warp': 'Warp'})
        self.framing_tool.set_hexpand(False)
        self.framing_tool.set_halign(Gtk.Align.CENTER)
        self.framing_tool.set_active_id('crop')
        framing.append(crop_actions)
        self.crop_preset_editor = Gtk.Box(spacing=8, halign=Gtk.Align.CENTER, visible=False)
        self.crop_preset_name = _entry("Preset name")
        self.crop_preset_name.set_max_length(64)
        self.crop_preset_name.connect('activate', lambda *_: self._save_crop_preset())
        self.crop_preset_name.connect('changed', lambda *_: self._sync_crop_preset())
        self.crop_preset_editor.append(Gtk.Label(label="Preset name", mnemonic_widget=self.crop_preset_name))
        self.crop_preset_editor.append(self.crop_preset_name)
        self.save_crop_named = Gtk.Button(label="Save preset")
        self.save_crop_named.connect('clicked', lambda *_: self._save_crop_preset())
        self.crop_preset_editor.append(self.save_crop_named)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect('clicked', lambda *_: self.crop_preset_editor.set_visible(False))
        self.crop_preset_editor.append(cancel)
        framing.append(self.crop_preset_editor)
        self.undo_crop_removal = Gtk.Button(label="Undo preset removal", halign=Gtk.Align.CENTER, visible=False)
        self.undo_crop_removal.connect('clicked', lambda *_: self._undo_crop_preset_removal())
        framing.append(self.undo_crop_removal)
        for parent, fields in (
            (framing, (("Left", self.crop_x), ("Top", self.crop_y), ("Width", self.crop_width), ("Height", self.crop_height))),
        ):
            grid = Gtk.Grid(row_spacing=8, column_spacing=8, halign=Gtk.Align.CENTER)
            for row, (label, widget) in enumerate(fields):
                caption = Gtk.Label(label=label, xalign=0, mnemonic_widget=widget)
                if row:
                    caption.set_margin_start(8)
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
        face.append(Gtk.Image(icon_name="pan-down-symbolic"))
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
        self.export_profile = Choice(PROFILES)
        self.export_profile.connect("changed", self._profile_changed)
        self.delivery_settings.append(self.export_profile)
        self.advanced_encoding = Gtk.Expander(label="Advanced encoding")
        advanced = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=10)
        quality_row = Gtk.Box(spacing=12)
        self.quality_label = Gtk.Label(label="Quality (CRF)", hexpand=True, xalign=0, mnemonic_widget=self.crf)
        quality_row.append(self.quality_label)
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
        self.export_mode_note = Gtk.Label(label="Separate files · selection comes from Import", xalign=0, wrap=True, css_classes=["dim-label"])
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
        self.monitor_label = Gtk.Label(xalign=0, ellipsize=3, visible=False, css_classes=["dim-label", "numeric"])
        export.append(self.monitor_label)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, vexpand=True)
        self.viewer = right
        self.preview_area = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True, css_classes=["viewport"])
        self.preview_area.set_size_request(220, 140)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._crop_begin)
        drag.connect("drag-update", self._crop_update)
        drag.connect("drag-end", self._crop_end)
        self.preview_area.add_controller(drag)
        self.preview_label = Gtk.Label(label="Preview appears after scan", xalign=0, ellipsize=3)
        self.preview_slider = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 1)
        self.preview_slider.set_draw_value(False)
        self.preview_slider.connect("value-changed", lambda *_: self._preview_scrubbed())
        preview_controls = Gtk.Box(spacing=6)
        start_button = Gtk.Button(icon_name="go-first-symbolic", tooltip_text="Go to sequence start")
        start_button.connect("clicked", lambda *_: self._preview_to_start())
        timeline_start = Gtk.Button(icon_name="media-skip-backward-symbolic", tooltip_text="Go to timeline start")
        timeline_start.connect("clicked", lambda *_: self.timeline_editor.to_start())
        self.timeline_start_button = timeline_start
        previous = Gtk.Button(icon_name="go-previous-symbolic", tooltip_text="Previous frame")
        previous.connect("clicked", lambda *_: self._step_preview(-1))
        self.play_button = Gtk.ToggleButton(icon_name="media-playback-start-symbolic", tooltip_text="Play this sequence in a loop")
        self.play_button.connect("toggled", lambda *_: self._toggle_preview_playback())
        next_button = Gtk.Button(icon_name="go-next-symbolic", tooltip_text="Next frame")
        next_button.connect("clicked", lambda *_: self._step_preview(1))
        for widget in (timeline_start, start_button, previous, self.play_button, next_button):
            preview_controls.append(widget)
        controls_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        left_spacer = Gtk.Box()
        left_spacer.set_hexpand(False)
        right_spacer = Gtk.Box()
        right_spacer.set_hexpand(False)
        controls_row.append(left_spacer)
        controls_row.append(preview_controls)
        controls_row.append(right_spacer)
        self.viewer_pair = Gtk.Grid(column_spacing=24, column_homogeneous=True, vexpand=True)
        self.source_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, vexpand=True)
        self.source_header = Gtk.Box(spacing=6, css_classes=["viewer-header"])
        self.source_heading = Gtk.Label(label="Source", xalign=0, css_classes=["heading"])
        self.source_dimensions = Gtk.Label(xalign=0, css_classes=["dim-label", "monospace"])
        self.source_frame_info = Gtk.Label(xalign=1, hexpand=True, ellipsize=3, css_classes=["dim-label", "monospace"])
        for widget in (self.source_heading, self.source_dimensions, self.source_frame_info): self.source_header.append(widget)
        self.source_column.append(self.source_header)
        self.preview_area.add_css_class('viewport')
        self.source_column.append(self.preview_area)
        self.timing_preview = Gtk.AspectFrame(ratio=16/9, obey_child=False, valign=Gtk.Align.START, vexpand=False)
        self.viewer_pair.attach(self.source_column, 0, 0, 1, 1)
        self.output_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, vexpand=True)
        self.output_header = Gtk.Box(spacing=6, css_classes=["viewer-header"])
        self.output_heading = Gtk.Label(label="Output", xalign=0, css_classes=["heading"])
        self.output_header.append(self.output_heading)
        self.output_dimensions = Gtk.Label(xalign=0, css_classes=["dim-label", "monospace"])
        self.output_frame_info = Gtk.Label(xalign=1, hexpand=True, ellipsize=3, css_classes=["dim-label", "monospace"])
        self.output_header.append(self.output_dimensions); self.output_header.append(self.output_frame_info)
        self.compare_button = Gtk.ToggleButton(label="Before", css_classes=["flat", "compact-button"],
                                               tooltip_text="Show the image before this tool (hold \\ to compare)")
        self.compare_button.connect("toggled", self._compare_changed)
        guides = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_top=6, margin_bottom=6, margin_start=6, margin_end=6)
        self.guide_thirds = Gtk.CheckButton(label="Rule of thirds", active=self._guides["thirds"])
        self.guide_safe = Gtk.CheckButton(label="Safe areas (90% / 80%)", active=self._guides["safe"])
        for check in (self.guide_thirds, self.guide_safe):
            check.connect("toggled", self._guides_changed); guides.append(check)
        guides.append(Gtk.Separator(margin_top=4, margin_bottom=4))
        guides.append(Gtk.Label(label="Frame guide", xalign=0, css_classes=["dim-label"]))
        self.guide_aspects = {}
        for key, label in ((None, "None"), (16 / 9, "16:9"), (9 / 16, "9:16"), (4 / 5, "4:5"), (1.0, "1:1"), (2.39, "2.39:1")):
            radio = Gtk.CheckButton(label=label, active=key is None)
            if self.guide_aspects: radio.set_group(next(iter(self.guide_aspects.values())))
            radio.connect("toggled", lambda b, k=key: self._aspect_guide_changed(k) if b.get_active() else None)
            self.guide_aspects[key] = radio; guides.append(radio)
        self.split_button = Gtk.ToggleButton(label="Split", css_classes=["flat", "compact-button"],
                                             tooltip_text="Split view: before on the left, after on the right. Drag the divider.")
        self.split_button.connect("toggled", lambda *_: self._redraw_viewers())
        self.guides_button = Gtk.MenuButton(icon_name="view-grid-symbolic", tooltip_text="Overlay guides",
                                            popover=Gtk.Popover(child=guides), css_classes=["flat", "compact-button"])
        self.output_column.append(self.output_header)
        self.output_area = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True, css_classes=["viewport"])
        self.output_column.append(self.output_area)
        self.source_view_controls = self._viewer_controls(self.preview_area, source=True)
        self.source_controls_row = Gtk.Box(spacing=12)
        self.source_view_controls.set_hexpand(True)
        self.source_view_controls.set_halign(Gtk.Align.CENTER)
        self.source_controls_row.append(self.source_view_controls)
        self.source_column.append(self.source_controls_row)
        output_controls = self._viewer_controls(self.output_area)
        output_controls.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL, margin_start=6, margin_end=6))
        output_controls.append(self.compare_button); output_controls.append(self.split_button)
        output_controls.append(self.guides_button)
        self.output_column.append(output_controls)
        self.preview_label.connect('notify::label', lambda *_: self._sync_viewport_headers())
        self.viewer_pair.attach(self.output_column, 1, 0, 1, 1)
        right.append(self.viewer_pair)
        right.append(self.preview_label)
        self.crop_panel = framing
        self.crop_panel.add_css_class("crop-panel")
        self.framing_header.set_center_widget(self.framing_tool)
        from .framing_transfer_ui import copy_framing, paste_framing
        transfer = Gtk.Box(spacing=6)
        for label, callback in (('Copy', copy_framing), ('Paste…', paste_framing)):
            button = Gtk.Button(label=label, tooltip_text=label + ' framing settings')
            button.connect('clicked', lambda _, f=callback: f(self))
            if label == 'Copy': self.copy_framing_button = button
            else: self.paste_framing_button = button
            transfer.append(button)
        self.framing_header.set_end_widget(transfer)
        for label, icon, action in (('Undo', 'edit-undo-symbolic', 'undo'), ('Redo', 'edit-redo-symbolic', 'redo')):
            button = Gtk.Button(action_name='win.' + action, tooltip_text=label)
            face = Gtk.Box(spacing=4)
            face.append(Gtk.Image(icon_name=icon)); face.append(Gtk.Label(label=label))
            button.set_child(face)
            transfer.append(button)
        right.append(framing)
        self.pan_zoom_editor = PanZoomEditor(self)
        right.append(self.pan_zoom_editor)
        self.straighten_editor = StraightenEditor(self)
        right.append(self.straighten_editor)
        self.warp_editor = WarpEditor(self)
        right.append(self.warp_editor)
        self.lens_editor = LensEditor(self)
        right.append(self.lens_editor)
        for editor in (self.crop_panel, self.pan_zoom_editor, self.straighten_editor, self.warp_editor, self.lens_editor):
            editor.set_halign(Gtk.Align.FILL)
            editor.add_css_class('framing-settings')
            child = editor.get_first_child()
            while child:
                child.set_halign(Gtk.Align.CENTER)
                child = child.get_next_sibling()
        warp_drag = Gtk.GestureDrag(button=1)
        warp_drag.connect("drag-begin", lambda _g,x,y:self.warp_editor.begin(x,y))
        warp_drag.connect("drag-update", lambda _g,x,y:self.warp_editor.move(x,y))
        warp_drag.connect("drag-end", lambda _g,x,y:self.warp_editor.end(x,y))
        self.output_area.add_controller(warp_drag)
        split_drag = Gtk.GestureDrag(button=1, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        split_drag.connect("drag-begin", self._split_drag_begin)
        split_drag.connect("drag-update", self._split_drag_update)
        split_drag.connect("drag-end", lambda *_: setattr(self, "_split_drag_x", None))
        self.output_area.add_controller(split_drag)
        self.framing_tool.connect('changed', lambda *_: self._show_framing_tool())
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
        self.viewer.append(self.retime_editor.sequence_controls)
        self.retime_workspace.append(Gtk.ScrolledWindow(child=self.retime_editor,
            hscrollbar_policy=Gtk.PolicyType.NEVER, hexpand=True, vexpand=True))
        self.trim_editor = TrimEditor(self)
        self.timing_content.append(self.trim_editor)
        self.deflicker_editor = DeflickerEditor(self)
        self.timing_content.append(self.deflicker_editor)
        self.timeline_editor = TimelineEditor(self)
        self.timeline_editor.add_css_class('timeline-panel')
        controls_row.get_parent().remove(controls_row)
        self.timeline_editor.transport.append(controls_row)
        self.play_all_button = Gtk.ToggleButton(tooltip_text='Play entire timeline')
        self.play_all_button.set_child(Gtk.Image.new_from_file(str(Path(__file__).with_name('icons') / 'play-all.svg')))
        self.play_all_button.update_property([Gtk.AccessibleProperty.LABEL], ['Play entire timeline'])
        self.play_all_button.connect('toggled', self._toggle_play_all)
        self.timeline_editor.transport.append(self.play_all_button)
        timing.append(self.timeline_editor)
        self.timing_page = timing
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=4)
        self.details.append(Gtk.Separator())
        self.details.append(Gtk.Label(label="File details", xalign=0, css_classes=["section-title"]))
        self.details_grid = Gtk.Grid(column_spacing=12, row_spacing=6, hexpand=True)
        self.detail_values = []
        for index, label in enumerate(("File type", "File size", "Dimensions")):
            self.details_grid.attach(Gtk.Label(label=label, xalign=0, css_classes=["dim-label"]), index * 2, 0, 1, 1)
            value = Gtk.Label(xalign=0, hexpand=True)
            self.details_grid.attach(value, index * 2 + 1, 0, 1, 1)
            self.detail_values.append(value)
        self.details.append(self.details_grid)
        self.metadata_grid = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE,
            min_children_per_line=2, max_children_per_line=2, column_spacing=16, row_spacing=4)
        self.details.append(self.metadata_grid)
        self.details_scroll = Gtk.ScrolledWindow(child=self.details, height_request=220,
            propagate_natural_height=False,
            hscrollbar_policy=Gtk.PolicyType.NEVER, vexpand=False)
        self.sequence_view.append(self.details_scroll)

        self._refresh_control_sensitivity()
        self.progress = Gtk.ProgressBar(show_text=True, text="Ready to export", ellipsize=3)
        export.append(self.progress)
        self.current_progress = Gtk.ProgressBar(show_text=True, text="No active file", ellipsize=3)
        export.append(self.current_progress)
        self.log = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.log_scroll = Gtk.ScrolledWindow(child=self.log, height_request=110,
            vexpand=True, hscrollbar_policy=Gtk.PolicyType.NEVER, css_classes=['render-log'])
        self.delivery_left.append(Gtk.Label(label="Render log", xalign=0, css_classes=["dim-label"], mnemonic_widget=self.log))
        self.delivery_left.append(self.log_scroll)
        self._refresh_delivery()
        self.tabs["Import"].set_active(True)

    def _show_page(self, name: str) -> None:
        previous_page = self.workspace.get_visible_child_name()
        if name != 'Import' and self.sequences and not self._import_confirmed:
            self.tabs['Import'].set_active(True)
            self._toast('Confirm your selection with Review sequences first.')
            return
        if name == 'Framing' and len(self._included_indices()) > 1 and self._framing_confirmation != self._workflow_signature():
            self.play_button.set_active(False)
            self.workspace.set_visible_child_name('Framing setup')
            return
        if previous_page and previous_page != name and not self._finish_crop_entry():
            self.tabs['Sequences' if previous_page == 'Framing setup' else previous_page].set_active(True)
            return
        if previous_page and previous_page != name:
            self._commit_project_from_ui()
        if name in ("Framing", "Timing") and hasattr(self, "timeline_editor"):
            project = self._project_from_ui()
            if self.active_ref not in project.selected_sequences:
                ref = project.selected_sequences[0] if project.selected_sequences else None
                if ref is not None:
                    self._preview_index = 0
                    self._apply_project(replace(project, active_sequence=ref))
        if hasattr(self, "timeline_editor"):
            self.timeline_editor.cancel_resume()
            target = self.framing_page if name == "Framing" else self.timing_page
            parent = self.timeline_editor.get_parent()
            if parent is not target:
                if parent: parent.remove(self.timeline_editor)
                target.append(self.timeline_editor)
            self.timeline_editor.set_visible(name in ("Framing", "Timing"))
        if name in ("Sequences", "Framing", "Timing"):
            parent = self.viewer.get_parent()
            if parent:
                parent.remove(self.viewer)
            if name == "Sequences":
                self.sequence_view.insert_child_after(self.viewer, self.sequence_range)
            elif name == "Framing":
                self.framing_page.insert_child_after(self.viewer, self.framing_page.get_first_child())
            else:
                self.retime_workspace.prepend(self.viewer)
        if name in ("Framing", "Timing"):
            parent = self.clip_picker.get_parent()
            if parent in (self.framing_header, self.timing_header): parent.set_start_widget(None)
            if name == "Framing": self.framing_header.set_start_widget(self.clip_picker)
            else: self.timing_header.set_start_widget(self.clip_picker)
        if name == 'Sequences':
            if self.preview_controls.get_parent() is not self.source_controls_row:
                self.preview_controls.get_parent().remove(self.preview_controls)
                self.source_controls_row.prepend(self.preview_controls)
        elif name in ('Framing', 'Timing'):
            if self.preview_controls.get_parent() is not self.timeline_editor.transport:
                self.preview_controls.get_parent().remove(self.preview_controls)
                self.timeline_editor.transport.prepend(self.preview_controls)
        if name != "Timing": self.trim_editor.cancel()
        self.viewer.set_visible(name != "Timing" or self.retime_tool.get_active())
        self._show_timing_tool()
        self.workspace.set_visible_child_name(name)
        self.preview_slider.set_visible(False)
        self.filmstrip.set_visible(name == "Sequences")
        if name == "Timing" and self.preview_area.get_parent() is self.source_column:
            self.source_column.remove(self.preview_area)
            self.timing_preview.set_child(self.preview_area)
            self.source_column.insert_child_after(self.timing_preview, self.source_header)
        elif name != "Timing" and self.preview_area.get_parent() is self.timing_preview:
            self.timing_preview.set_child(None)
            self.source_column.remove(self.timing_preview)
            self.source_column.insert_child_after(self.preview_area, self.source_header)
        self.source_heading.set_label(("Reference area" if self.deflicker_tool.get_active() else "Output preview") if name == "Timing" else "Source")
        if name != "Timing":
            for widget in (self.filmstrip, self.preview_slider):
                parent = widget.get_parent()
                if parent is not self.viewer:
                    parent.remove(widget); self.viewer.append(widget)
        self.source_heading.set_visible(name == "Framing" or (name == "Timing" and not self.deflicker_tool.get_active()))
        self.output_column.set_visible(name == "Framing")
        self.viewer_pair.get_layout_manager().get_layout_child(self.source_column).set_column_span(1 if name == "Framing" else 2)
        self.timeline_start_button.set_visible(name != 'Sequences')
        self.framing_tool.set_visible(name == 'Framing')
        self.crop_panel.set_visible(name == 'Framing' and self.framing_tool.get_active_id() == 'crop')
        self.pan_zoom_editor.set_visible(name == 'Framing' and self.framing_tool.get_active_id() == 'pan_zoom')
        self.straighten_editor.set_visible(name == 'Framing' and self.framing_tool.get_active_id() == 'straighten')
        self.warp_editor.set_visible(name == 'Framing' and self.framing_tool.get_active_id() == 'warp')
        self.lens_editor.set_visible(name == 'Framing' and self.framing_tool.get_active_id() == 'lens')
        self.source_dimensions.set_visible(name == "Framing")
        self.source_header.set_visible(name in ('Framing', 'Timing'))
        self.preview_label.set_visible(name == 'Sequences')
        self.source_view_controls.set_halign(Gtk.Align.END if name == 'Sequences' else Gtk.Align.CENTER)
        self.viewer.set_vexpand(name != 'Timing')
        self.viewer.set_valign(Gtk.Align.START if name == 'Timing' else Gtk.Align.FILL)
        self.viewer_pair.set_vexpand(name != 'Timing')
        self.source_view_controls.set_visible(name in ("Sequences", "Framing", "Timing"))
        self.preview_area.set_size_request(220, 90 if name == 'Sequences' else 120 if name == 'Framing' else 140)
        self._cancel_detail()
        self._update_preview()
        if name == "Export": self._refresh_delivery()
        if name == "Sequences": self._refresh_sequence_order()
        self._refresh_control_sensitivity()

    def _show_framing_tool(self):
        if not self._finish_crop_entry(): return
        self.play_button.set_active(False)
        self._viewports.clear()
        self._cancel_detail()
        moving = self.framing_tool.get_active_id() == 'pan_zoom'
        self.crop_panel.set_visible(self.framing_tool.get_active_id() == 'crop')
        self.straighten_editor.set_visible(self.framing_tool.get_active_id() == 'straighten')
        self.warp_editor.set_visible(self.framing_tool.get_active_id() == 'warp')
        self.lens_editor.set_visible(self.framing_tool.get_active_id() == 'lens')
        self.pan_zoom_editor.set_visible(moving)
        self._update_preview()
        self.pan_zoom_editor.sync()
        self.straighten_editor.sync()

    def _show_timing_tool(self) -> None:
        if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
        if not hasattr(self, "trim_editor"): return
        self.play_button.set_active(False)
        trimming = self.trim_tool.get_active()
        self.retime_editor.sequence_controls.set_visible(self.tabs['Timing'].get_active() and self.retime_tool.get_active())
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
            for widget in (self.filmstrip, self.preview_slider):
                parent = widget.get_parent()
                if parent is not footer:
                    if parent: parent.remove(widget)
                    footer.append(widget)
            self.source_heading.set_label("Reference area" if deflickering else "Output preview")
            self.source_heading.set_visible(not deflickering)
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
        try:
            crop = Crop(
                crop_enabled=self.crop_enabled.get_active(),
                crop_x=self.crop_x.get_value_as_int(), crop_y=self.crop_y.get_value_as_int(),
                crop_width=_optional_int(self.crop_width.get_text()),
                crop_height=_optional_int(self.crop_height.get_text()),
                crop_ratio=getattr(self, '_crop_ratio', None))
        except ValueError:
            if not getattr(self, '_crop_ratio', None): raise
            # Keep the committed rectangle visible while a locked numeric entry is incomplete.
            crop = replace(Crop.of(self.history.current.settings_for(self.active_ref)),
                           crop_enabled=self.crop_enabled.get_active())
        return RenderSettings(
            input_fps=self.input_fps.get_value(),
            output_fps=self.output_fps.get_value(),
            codec_id=self.codec_combo.get_active_id() or "h264_mp4",
            crf=self.crf.get_value_as_int(),
            scale=self.scale_combo.get_active_id() or "original",
            custom_width=_optional_int(self.custom_width.get_text()),
            custom_height=_optional_int(self.custom_height.get_text()),
            output_basename=self.basename_entry.get_text(),
            **asdict(crop),
            **asdict(getattr(self, '_pan_zoom', PanZoom())),
            **asdict(getattr(self, '_straighten', Straighten())),
            **asdict(getattr(self, '_warp', Warp())),
            **asdict(getattr(self, '_lens', Lens())),
            trim_start=self._trim_start, trim_end=self._trim_end, hold_seconds=self._hold_seconds,
            hold_saved_seconds=self._hold_saved_seconds,
            retime_enabled=self.retime_enabled.get_active(),
            retime_speed=self.retime_speed.get_value(),
            retime_preset=self.retime_preset.get_active_id() or "linear",
            retime_nodes=self._retime_nodes,
            deflicker_enabled=self._deflicker_enabled, deflicker_strength=self._deflicker_strength,
            deflicker_window=self._deflicker_window, deflicker_region=self._deflicker_region,
        )

    def _project_from_ui(self) -> Project:
        return project_from_editor(
            self.history.current, self._settings(), self._sequence_indices,
            [self._catalog.get_item(index).ref for index in self._included_indices()],
            self.active_ref, self._scanned_root, self.output_entry.get_text(),
            self.sequence_mode.get_active_id() == "combined" if hasattr(self, "sequence_mode") else self.history.current.combine_sequences,
        )

    def _custom_size_changed(self) -> None:
        """Typing one dimension at a time must not be reverted; commit once the pair is usable."""
        if not self._applying_project and self.scale_combo.get_active_id() == "custom":
            texts = [entry.get_text().strip() for entry in (self.custom_width, self.custom_height)]
            if any(texts) and not all(text.isdecimal() and int(text) >= 2 for text in texts):
                self.export_issue.set_label("Enter a custom width and height of at least 2 pixels, or leave both blank.")
                self.export_issue.set_visible(True)
                self.render_button.set_sensitive(False)
                self._delivery_project = None; self.planned_files.refresh(Project(), [])
                return
        self._commit_project_from_ui()
        if hasattr(self, "delivery_settings"): self._refresh_delivery()

    def _commit_project_from_ui(self) -> None:
        if not self._applying_project:
            if hasattr(self, 'timeline_editor') and not self.timeline_editor._resuming:
                self._set_play_all(False)
            sequence = self._preview_sequence()
            try:
                settings = self._settings()
                if sequence: TimingMap(settings, sequence.frame_count).output_frames
                project = self._project_from_ui()
            except ValueError as error:
                self._applying_project = True
                try:
                    self._apply_render_settings(self.history.current.settings_for(self.active_ref))
                finally:
                    self._applying_project = False
                self._toast(str(error))
                return
            self.history.commit(project)
            self._refresh_control_sensitivity()
            self._refresh_document_state()
            self._redraw_viewers()

    def _apply_project(self, project: Project, *, rescan: bool = False) -> None:
        if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
        if hasattr(self, 'pan_zoom_editor'): self.pan_zoom_editor.pending.clear()
        if hasattr(self, 'straighten_editor'): self.straighten_editor.pending.clear()
        if hasattr(self, 'warp_editor'): self.warp_editor.pending.clear()
        if hasattr(self, 'lens_editor'): self.lens_editor.pending.clear()
        if hasattr(self, '_warp_preview'): self._warp_preview.clear(); self._warp_preview_before.clear()
        needs_scan = rescan or self._scanned_root != project.input_folder
        if needs_scan:
            self._cancel_scan()
        self._applying_project = True
        try:
            self.input_entry.set_text(project.input_folder)
            self.output_entry.set_text(project.output_folder)
            if needs_scan:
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
        if needs_scan and (project.input_folder or project.clips):
            self._request_scan(_ScanRequest("apply", project=project))

    def _apply_render_settings(self, settings: RenderSettings) -> None:
        self._pan_zoom = PanZoom.of(settings)
        self._straighten = Straighten.of(settings)
        self._warp = Warp.of(settings)
        self._lens = Lens.of(settings)
        self._trim_start, self._trim_end, self._hold_seconds = settings.trim_start, settings.trim_end, settings.hold_seconds
        self._hold_saved_seconds = settings.hold_saved_seconds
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
        self._crop_ratio = settings.crop_ratio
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
        if hasattr(self, "timeline_editor"):
            self.timeline_editor.cancel_resume()
            self.timeline_editor._project = None
            self.timeline_editor.fit()
        if hasattr(self, "_output_positions"): self._output_positions.clear()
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
        if not sequence_card:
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
        item.text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
        item.text_box.append(item.title_label)
        item.text_box.append(item.subtitle_label)
        card.append(item.text_box)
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
            item.check.set_tooltip_text(f"Import {caption}")
            item.check.set_active(self.import_selection.is_selected(item.get_position()))
        self._layout_sample(item)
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
        if item.get_item() is None: return
        index = item.get_position()
        if check.get_active() == self.import_selection.is_selected(index): return
        if check.get_active(): self.import_selection.select_item(index, False)
        else: self.import_selection.unselect_item(index)

    def _import_selection_changed(self, *_):
        if not hasattr(self, 'review'): return
        count = self.import_selection.get_selection().get_size()
        self.review.set_sensitive(bool(count) and not getattr(self, '_scan_busy', False))
        self.review.set_label(f'Review {count} sequences')
        if not self._applying_project: self._import_confirmed = False
        for item in tuple(self._bound_cards):
            if item.check is not None and item.get_item() is not None:
                item.check.set_active(self.import_selection.is_selected(item.get_position()))

    def _invert_import_selection(self):
        selected = Gtk.Bitset.new_range(0, len(self.sequences))
        selected.subtract(self.import_selection.get_selection())
        self.import_selection.set_selection(selected, Gtk.Bitset.new_range(0, len(self.sequences)))

    def _confirm_import(self):
        if not self._finish_crop_entry(): return
        selected = self.import_selection.get_selection()
        if selected.is_empty(): return
        self._applying_project = True
        try: self.export_selection.set_selection(selected, Gtk.Bitset.new_range(0, len(self.sequences)))
        finally: self._applying_project = False
        project = self._project_from_ui()
        if self.active_ref not in project.selected_sequences:
            project = replace(project, active_sequence=project.selected_sequences[0])
        self.history.commit(project)
        self._apply_project(project)
        self._import_confirmed = True
        self.tabs['Sequences'].set_active(True)
        self._refresh_sequence_order()

    def _workflow_signature(self):
        project = self._project_from_ui()
        return project.selected_sequences, project.combine_sequences

    def _open_in_framing(self):
        if not self._finish_crop_entry(): return
        self._commit_project_from_ui()
        self._framing_confirmation = self._workflow_signature()
        self.tabs['Framing'].set_active(True)
        self._show_page('Framing')

    def _layout_sample(self, item):
        if item.check is None: return
        listing = self.sample_view.get_active_id() == 'list'
        size = int(self.sample_size.get_value())
        item.get_child().set_orientation(Gtk.Orientation.HORIZONTAL if listing else Gtk.Orientation.VERTICAL)
        item.picture.thumbnail_size = 100 if listing else size
        item.picture.thumbnail_height = 64 if listing else round(size * .6)
        item.picture.set_size_request(item.picture.thumbnail_size, item.picture.thumbnail_height)
        item.picture.set_hexpand(not listing)
        item.picture.queue_resize()

    def _update_sample_layout(self):
        listing = self.sample_view.get_active_id() == 'list'
        size = int(self.sample_size.get_value())
        self.samples.set_min_columns(1)
        self.samples.set_max_columns(1 if listing else max(1, min(8, (self.get_width() - 72) // (size + 24))))
        self.sample_size.set_sensitive(not listing)
        for item in tuple(self._bound_cards): self._layout_sample(item)

    def _export_selection_changed(self, *_):
        self._commit_project_from_ui()
        if not self._applying_project:
            self.play_button.set_active(False)
            if hasattr(self, 'timeline_editor'): self.timeline_editor.cancel_resume()
            self._update_preview()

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
        pending = self._scan_pending
        self._scan_pending = None
        if self._scan_active:
            self._scan_active.set()
        self._set_scan_busy(False)
        self.input_entry.set_text(self._scanned_root)
        if pending and pending[1].completion:
            pending[1].completion(None, "File operation was cancelled.")

    def _stop_background_work(self) -> None:
        if getattr(self, '_gui_server', None) is not None:
            self._gui_server.close()
            self._gui_server = None
        if getattr(self, "_preferences_window", None): self._preferences_window.close()
        if getattr(self, "_preferences_handler", None) is not None:
            self.settings_store.disconnect(self._preferences_handler)
            self._preferences_handler = None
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
            scope = request.scope
            if scope and request.kind == "open":
                scope.read(request.path)
                if request.path.stat().st_size > 8 * 1024**2:
                    raise ValueError("Project exceeds the 8 MiB automation limit.")
            binding = ProjectFile(request.path) if request.kind == "open" else None
            project = binding.load() if binding else request.project
            loaded_project = project
            if scope:
                scope.project(project)
                if request.kind == "import":
                    scope.scan(replace(project, input_folder=request.root))
                elif request.kind not in {"relink-review", "relink"}:
                    scope.scan(project)
            if request.kind == "relink-review":
                result = review_relink(project, request.review["old_path"], request.review["new_path"], cancel.is_set, check_path=scope.read if scope else None)
            else:
                if request.kind == "relink":
                    project = apply_relink(project, request.review, request.choices, cancel.is_set, check_path=scope.read if scope else None)
                    if scope: scope.scan(project)
                if request.kind == "import":
                    project, sequences = import_folder(project, request.root, cancel.is_set)
                else:
                    sequences = scan_project(project, cancel.is_set)
                if request.kind in {"apply", "relink"}:
                    known = set(project.known_refs())
                    sequences = [sequence for sequence in sequences if SequenceRef.of(sequence) in known]
                if scope:
                    scope.project(project)
                    scope.sequences(sequences)
                if request.kind != "apply":
                    project = capture_sources(project, sequences, cancel.is_set, check_path=scope.read if scope else None)
                missing = missing_source_paths(project, sequences) if request.kind in {"open", "relink", "apply"} and not cancel.is_set() else []
                result = project.input_folder, project, sequences, missing, binding, loaded_project
        except Exception as failure:
            error = "File operation is outside the configured file roots." if isinstance(failure, PermissionError) and request.scope else str(failure)
        GLib.idle_add(self._scan_done, generation, request, result, error)

    def _scan_done(self, generation, request, result, error) -> bool:
        self._scan_active = None
        if generation != self._scan_generation and request.completion:
            request.completion(None, "File operation was cancelled.")
        if generation == self._scan_generation:
            self._set_scan_busy(False)
            if request.session_id is not None and request.session_id != self.history.session_id:
                error = "GUI project session changed during the file operation."
            if request.revision is not None and request.revision != self.history.revision:
                error = "Project changed while reviewing replacements. Choose the folder again."
            if error is not None:
                self.input_entry.set_text(self._scanned_root)
                self._toast(f"Could not read folders or project: {error}")
            elif request.kind == "relink-review" and not request.completion:
                self._relink_dialog = present_relink_review(
                    self, result, lambda choices: self._apply_relink_review(result, choices, request.revision),
                    lambda: self._choose_replacement(result["old_path"]))
            elif request.kind != "relink-review":
                root, project, sequences, missing, binding, loaded_project = result
                try:
                    if request.kind == "apply":
                        # History restoration refreshes availability without importing new clips.
                        known = set(project.known_refs())
                        sequences = [seq for seq in sequences if SequenceRef.of(seq) in known]
                    candidate = ProjectSession(project)
                    candidate.set_catalog(sequences)
                    project = candidate.current
                    if request.validate: request.validate(project)
                except (ValueError, RuntimeError, PermissionError) as failure:
                    self.input_entry.set_text(self._scanned_root)
                    self._toast(f"Could not apply project: {failure}")
                    if request.completion: request.completion(None, str(failure))
                    self._start_scan()
                    return False
                self._applying_project = True
                try:
                    self._populate_sequences(root, sequences)
                    self._restore_selection(project)
                finally:
                    self._applying_project = False
                if request.kind == "import":
                    project = replace(project, active_sequence=self.active_ref)
                    self._remember_folder("last-input-folder", root)
                if request.kind == "open":
                    self.project_path = request.path
                    self._project_file = binding
                    self._missing_paths = []
                    self.history = ProjectSession(project)
                    self._framing_clipboard = None
                    self.saved_project = loaded_project
                elif request.kind != "apply":
                    self.history.commit(project)
                self.history.set_catalog(sequences)
                self._apply_project(project)
                self._applying_project = True
                try:
                    self.import_selection.set_selection(self.export_selection.get_selection(), Gtk.Bitset.new_range(0, len(self.sequences)))
                    # Publishing a scan is not a user selection change: relink/history keep the Review confirmation.
                    self._import_selection_changed()
                finally: self._applying_project = False
                if request.kind == 'import':
                    self._import_confirmed = False
                    self._framing_confirmation = None
                    self.tabs['Import'].set_active(True)
                elif request.kind == "open":
                    self._import_confirmed = True
                    self._framing_confirmation = self._workflow_signature()
                    self.tabs["Framing" if sequences else "Import"].set_active(True)
                if missing and not request.completion:
                    self._show_missing_paths(missing)
                elif request.kind == "open":
                    self._toast(f"Opened {request.path.name}.")
                elif request.kind == "relink":
                    self._missing_paths = []
                    self._toast("Verified clips relinked. Save to keep the updated references.")
            if request.completion:
                summary = result if request.kind == "relink-review" else {
                    "session_id": self.history.session_id, "revision": self.history.revision,
                    "missing": result[3] if result and not error else []}
                request.completion(summary, error)
        self._start_scan()
        return False

    def _inspect_sample(self, index: int) -> None:
        if self.import_selection.is_selected(index): self.import_selection.unselect_item(index)
        else: self.import_selection.select_item(index, False)

    def _pick_clip(self, index: int) -> None:
        self.clip_picker.popdown()
        self.sequence_selection.set_selected(index)

    def _grid_selected(self, selection, _property) -> None:
        if hasattr(self, "timeline_editor") and not self._applying_project: self.timeline_editor.cancel_resume()
        index = selection.get_selected()
        if self._applying_project or index == Gtk.INVALID_LIST_POSITION:
            return
        ref = self._catalog.get_item(index).ref
        if ref != self.active_ref:
            if not self._finish_crop_entry():
                selection.set_selected(self._sequence_indices[self.active_ref])
                return
            self._selected_crop_preset = None
            self._draw_crop = False
            self.crop_preset_editor.set_visible(False)
            project = replace(self._project_from_ui(), active_sequence=ref)
            self.history.commit(project)
            self._preview_index = 0
            self._apply_project(project)

    def _render_selected(self, *, overwrite=False, completion=None) -> None:
        if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
        def failed(message):
            self.export_issue.set_label(message)
            self.progress.set_text(message)
            self._append_log(message)
            self._toast(message)
            if completion: completion(None, ValueError(message))
        if (getattr(self, '_crop_ratio', None) or getattr(self, 'pan_zoom_editor', None)) and not self._finish_crop_entry():
            failed('Finish or correct the pending framing values before export.')
            return
        if self._rendering:
            failed("A render is already running.")
            return
        selected = [self.sequences[index] for index in self._included_indices()]
        if not selected:
            failed("No sequences selected. Confirm the Import selection first.")
            return
        output_text = self.output_entry.get_text()
        if not output_text.strip():
            failed("Choose an output folder.")
            return
        try:
            output_dir = Path(output_text).expanduser()
            project = self._project_from_ui()
            selected = project.ordered_sequences(self.sequences)
            # All scanned sequences: names that collide anywhere get the same stable id the CLI/MCP use.
            existing = [path for path in planned_outputs(project, self.sequences, output_dir) if path.exists()]
            if existing and not overwrite:
                if completion:
                    failed('Output already exists; explicitly allow overwrite.')
                    return
                dialog = Adw.AlertDialog(heading="Replace existing exports?",
                                        body="Existing files will be replaced only after each render succeeds.")
                dialog.add_response("cancel", "Cancel")
                dialog.add_response("replace", "Replace")
                dialog.set_response_appearance("replace", Adw.ResponseAppearance.DESTRUCTIVE)
                dialog.set_default_response("cancel")
                dialog.set_close_response("cancel")
                dialog.connect("response", lambda _dialog, response: self._render_selected(overwrite=True) if response == "replace" else None)
                dialog.present(self)
                return
        except (OSError, RuntimeError, ValueError) as error:
            failed(f"Cannot start render: {error}")
            return
        self._export_completion = completion
        self._export_snapshot = project
        self._rendering = True
        self._export_started = GLib.get_monotonic_time() / 1e6
        self._cancel_requested = False
        self._peak_cpu = self._peak_mem = self._peak_gpu = None
        self.runner = FFmpegRunner()
        self.render_button.set_sensitive(False)
        self._pending_export = (selected, output_dir, project, overwrite, tuple(self.sequences))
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
        if getattr(self, '_detail_runner', None):
            self._cancel_detail()
            return True
        if self._playback_building or self._still_runner or self._playback_closing:
            return True
        selected, output_dir, project, overwrite, catalog = self._pending_export
        self._pending_export = None
        self.progress.set_text("Starting export…")
        self.progress.set_show_text(True)
        try:
            threading.Thread(target=self._render_worker, args=(selected, output_dir, project, overwrite, catalog), daemon=True).start()
        except RuntimeError as error:
            self._render_finished(f"Cannot start render: {error}")
        return False

    def _render_worker(self, selected: list[Sequence], output_dir: Path, project: Project, overwrite=False, catalog=None) -> None:
        message = "Render queue finished."
        result = None
        try:
            _validate_source_crops(project, selected)
            result = render_project(
                project, list(catalog if catalog is not None else selected), output_dir, self.runner, self._preview_cache_root() / 'export-analysis',
                overwrite=overwrite,
                status=lambda *args: GLib.idle_add(self._export_status, *args),
                log=lambda text: GLib.idle_add(self._append_log, text),
            )
            message = result.message
        except Exception as error:
            message = "Render cancelled." if self._cancel_requested else f"Render failed: {error}"
        finally:
            GLib.idle_add(self._render_finished, message, result)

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
        if (getattr(self, '_crop_ratio', None) or getattr(self, 'pan_zoom_editor', None)) and not self._finish_crop_entry(): return True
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
        if (getattr(self, '_crop_ratio', None) or getattr(self, 'pan_zoom_editor', None)) and not self._finish_crop_entry(): return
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
        choices = codec_choices("." + format_id)
        self.codec_combo.set_choices(choices)
        if self.codec_combo.get_active_id() not in choices:
            self.codec_combo.set_active_id(next(iter(choices)))

    def _profile_changed(self, *_args) -> None:
        if self._syncing_delivery:
            return
        selected = self.export_profile.get_active_id()
        if selected:
            self.codec_combo.set_choices(codec_choices(CODECS[selected].extension, selected))
            self.codec_combo.set_active_id(selected)

    def _refresh_delivery(self) -> None:
        if self._rendering or self._syncing_delivery or not self.tabs["Export"].get_active():
            return
        codec_id = self.codec_combo.get_active_id() or "h264_mp4"
        codec = CODECS[codec_id]
        self._syncing_delivery = True
        try:
            self.format_choice.set_active_id(codec.extension[1:])
            self.codec_combo.set_choices(codec_choices(codec.extension, codec_id))
            self.export_profile.set_choices({key: label for key, label in PROFILES.items()
                                             if CODEC_FAMILIES[key] == CODEC_FAMILIES[codec_id]})
            self.export_profile.set_active_id(codec_id)
        finally:
            self._syncing_delivery = False
        self.crf.set_sensitive(codec.crf is not None)
        self.quality_label.set_label(f"Quality ({codec.quality.upper()})" if codec.crf is not None else "Quality")
        self.custom_size_row.set_visible(self.scale_combo.get_active_id() == "custom")
        self.encoding_note.set_label(
            f"NVIDIA NVENC {codec.preset} · CQ 1–51: lower gives higher quality; 0 is automatic."
            if codec.hardware else
            f"{codec.preset.capitalize()} encoder preset · lower CRF gives higher quality."
            if codec.preset else "Quality is fixed by the selected codec profile; CRF is not used.")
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
        self.export_mode_note.set_label(("Combined file · order comes from Sequences" if project.combine_sequences else "Separate files · selection comes from Import"))
        destination = str(Path(project.output_folder).expanduser()) if project.output_folder.strip() else "Choose an output folder"
        self.export_destination.set_label(destination)
        self.export_destination.set_tooltip_text(destination)
        issue = 'Select sequences in Import and click Review sequences.' if not selected else 'Choose an output folder to export.' if not project.output_folder.strip() else ''
        self.export_issue.set_label(issue)
        self.export_issue.set_visible(bool(issue))
        self.render_button.set_sensitive(bool(selected))
        signature = (project, tuple(id(sequence) for sequence in selected))
        if signature != self._delivery_project:
            self._delivery_project = signature
            self.planned_files.refresh(project, selected, self.sequences)

    def _export_status(self, phase, index, count, name, value=0, total=None) -> bool:
        fraction = min(max(value / total, 0), 1) if total else 0
        overall = ((index - 1 + (fraction if phase == "Rendering" else 0)) / count) if phase != "Checking" else 0
        self.progress.set_fraction(overall)
        try:
            from .export_ui import eta_text
            eta = eta_text(self._export_started, overall, GLib.get_monotonic_time() / 1e6)
        except (ImportError, AttributeError):
            eta = None
        self.progress.set_text(f"Overall · {min(index, count)} of {count} files · {overall:.0%}" + (f" · {eta}" if eta else ""))
        self.current_progress.set_fraction(fraction)
        detail = f" · {value} / {total} frames" if total else ""
        self.current_progress.set_text(f"{phase} · {name}{detail}")
        return False

    def _sequence_mode_changed(self, *_args) -> None:
        if self._applying_project:
            return
        self.play_button.set_active(False)
        if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
        self.history.commit(self._project_from_ui())
        self._refresh_document_state()
        self._refresh_sequence_order()
        self._update_preview()

    def _setup_order_row(self, _factory, item) -> None:
        row = OrderRow(spacing=12, css_classes=['sequence-row'])
        item.check = None
        item.number = Gtk.Label(width_chars=2, css_classes=['dim-label'])
        row.append(item.number)
        item.picture = Gtk.DrawingArea(width_request=96, height_request=60)
        item.picture.set_draw_func(lambda area, ctx, w, h: self._draw_thumbnail(ctx, w, h,
            self._get_thumbnail(area, item.get_item().sequence.frames[0]) if item.get_item() else None))
        row.append(item.picture)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
        item.order_label = Gtk.Label(xalign=0, ellipsize=3, hexpand=True, css_classes=['heading'])
        item.order_info = Gtk.Label(xalign=0, ellipsize=3, css_classes=['dim-label'])
        text.append(item.order_label); text.append(item.order_info); row.append(text)
        item.move_up = Gtk.Button(icon_name='go-up-symbolic', tooltip_text='Move sequence earlier', valign=Gtk.Align.CENTER)
        item.move_down = Gtk.Button(icon_name='go-down-symbolic', tooltip_text='Move sequence later', valign=Gtk.Align.CENTER)
        for button, step in ((item.move_up, -1), (item.move_down, 1)):
            button.connect('clicked', lambda _, d=step: self._move_sequence(item.get_item().ref, d) if item.get_item() else None)
            row.append(button)
        self.order_drag.attach(row, item)
        item.set_child(row)

    def _bind_order_row(self, _factory, item) -> None:
        self.order_drag.bind(item.get_child(), item)
        sequence = item.get_item().sequence
        self._thumbnail_areas.add(item.picture)
        item.number.set_label(str(item.get_position()+1))
        item.order_label.set_label(sequence.frames[0].stem)
        item.order_info.set_label(f'{sequence.frame_count:,} frames · {sequence.directory.name}')
        item.move_up.set_sensitive(item.get_position()>0)
        item.move_down.set_sensitive(item.get_position()+1<self.order_model.get_n_items())
        item.picture.queue_draw()

    def _order_selected(self, selection, *_):
        if getattr(self, '_syncing_order', False): return
        item = selection.get_selected_item()
        if item: self.sequence_selection.set_selected(self._sequence_indices[item.ref])

    def _order_key(self, _controller, key, _code, _state):
        if key not in (Gdk.KEY_Up, Gdk.KEY_Down): return False
        item = self.order_selection.get_selected_item()
        if item: self._move_sequence(item.ref, -1 if key == Gdk.KEY_Up else 1)
        return True

    def _drop_order(self, value, item):
        if not item.get_item() or self._rendering: return False
        project = self._project_from_ui()
        refs = list(project.selected_sequences)
        source = next((SequenceRef.of(seq) for seq in self.sequences if str(seq.frames[0]) == value), None)
        target = item.get_item().ref
        if source not in refs or target not in refs: return False
        distance = refs.index(target) - refs.index(source)
        for _ in range(abs(distance)): project = project.move_sequence(source, 1 if distance > 0 else -1)
        self.history.commit(project)
        self._refresh_sequence_order(); self._refresh_document_state()
        return True

    def _refresh_sequence_order(self) -> None:
        if not hasattr(self,'order_model') or not self.tabs['Sequences'].get_active():
            return
        project = self._project_from_ui()
        items = [_CatalogItem(self.sequences[self._sequence_indices[ref]]) for ref in project.selected_sequences if ref in self._sequence_indices]
        self._syncing_order = True
        if [self.order_model.get_item(i).ref for i in range(self.order_model.get_n_items())] != [item.ref for item in items]:
            self.order_model.splice(0,self.order_model.get_n_items(),items)
        self.order_button.set_sensitive(len(items)>0 and not self._rendering)
        self.sequence_folder.set_label(f'{len(items)} imported sequences')
        self.selection_summary.set_label(f'{len(items)} imported · change inclusion in Import')
        active = next((i for i, item in enumerate(items) if item.ref == self.active_ref), Gtk.INVALID_LIST_POSITION)
        self.order_selection.set_selected(active)
        self._syncing_order = False

    def _move_sequence(self, ref, direction) -> None:
        project = self._project_from_ui().move_sequence(ref,direction)
        self.history.commit(project)
        self._refresh_sequence_order()
        self._refresh_document_state()
        if hasattr(self, "timeline_editor"): self.timeline_editor.sync()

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
            saved = list_export_presets()
            for item in saved:
                choice(item["name"], Path(item["path"]))
            if not saved:
                rows.append(Gtk.Label(label="No saved presets", css_classes=["dim-label"]))
        except (OSError, ValueError) as error:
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
            settings = load_export_preset(name, path.parent if path is not None else None)
            path = None if name in EXPORT_BUILTINS else (path or preset_dir() / f"{name}.json")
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
        self._project_file = None
        self.history = ProjectSession()
        self.saved_project = self.history.current
        self._framing_clipboard = None
        self._import_confirmed = False
        self._framing_confirmation = None
        self._viewports = {}
        self._selected_crop_preset = None
        self._draw_crop = False
        self.crop_preset_editor.set_visible(False)
        self._apply_project(self.history.current, rescan=True)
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
        dialog = Adw.AlertDialog(heading="Locate missing photos", body=f"Unavailable or incomplete sources: {names}. Your saved edits are retained.")
        dialog.add_response("choose", "Choose folder…")
        dialog.add_response("ok", "Continue offline")
        dialog.set_default_response("ok")
        dialog.set_close_response("ok")
        dialog.connect("response", self._missing_path_response)
        dialog.present(self)

    def _missing_path_response(self, _dialog: Adw.AlertDialog, response: str) -> None:
        if response == "choose" and self._missing_paths:
            self._choose_replacement(self._missing_paths[0])

    def _choose_replacement(self, old_path) -> None:
        dialog = Gtk.FileDialog(title=f"Locate photos from {Path(old_path).name}")
        dialog.select_folder(self, None, lambda chooser, result: self._replacement_folder_chosen(chooser, result, old_path))

    def _replacement_folder_chosen(self, dialog: Gtk.FileDialog, result: Gio.AsyncResult, old_path=None) -> None:
        try:
            folder = dialog.select_folder_finish(result)
            if not folder or not folder.get_path() or (old_path is None and not self._missing_paths):
                return
            old_path = old_path or self._missing_paths[0]
            self._request_scan(_ScanRequest("relink-review", project=self.history.current,
                review={"old_path": old_path, "new_path": folder.get_path()}, revision=self.history.revision))
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._toast(f"Could not choose folder: {error}")
        except ValueError as error:
            self._toast(f"Could not review replacements: {error}")

    def _apply_relink_review(self, review, choices, revision) -> None:
        if revision != self.history.revision:
            self._toast("Project changed after review. Choose the folder again.")
            return
        self._request_scan(_ScanRequest("relink", project=self.history.current,
                                       review=review, choices=choices, revision=revision))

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
                self._write_project(Path(file.get_path()), after_save, overwrite=True)
        except GLib.Error as error:
            if not error.matches(Gtk.DialogError.quark(), Gtk.DialogError.DISMISSED):
                self._toast(f"Could not save project: {error}")

    def _write_project(self, path: Path, after_save=None, *, overwrite=False, completion=None, scope=None) -> None:
        if self._saving or self._scan_busy:
            self._toast("Wait for the current project operation to finish.")
            return
        if (getattr(self, '_crop_ratio', None) or getattr(self, 'pan_zoom_editor', None)) and not self._finish_crop_entry(): return
        project = self._project_from_ui()
        self.history.commit(project)
        self._saving = True
        self._refresh_document_state()
        try:
            binding = self._project_file
            if binding is None or binding.path != path.resolve():
                binding = ProjectFile(path)
            threading.Thread(target=self._save_project_worker,
                             args=(path, project, tuple(self.sequences), after_save, binding, overwrite, completion, scope), daemon=True).start()
        except (OSError, RuntimeError, ValueError) as error:
            self._project_write_done(path, project, after_save, str(error), completion=completion)

    def _save_project_worker(self, path, project, sequences, after_save, binding, overwrite, completion=None, scope=None) -> None:
        from ._storage import PublishedFileError
        error = None
        published = False
        try:
            if scope:
                scope.project(project); scope.sequences(sequences); scope.write(path)
            _validate_source_crops(project, sequences)
            binding.save(project, overwrite=overwrite)
        except Exception as failure:
            error = str(failure)
            published = isinstance(failure, PublishedFileError)
        GLib.idle_add(self._project_write_done, path, project, after_save, error, binding, completion, published)

    def _project_write_done(self, path, project, after_save, error, binding=None, completion=None, published=False) -> bool:
        self._saving = False
        if error is None or published:
            self.project_path = path
            self._project_file = binding
        if error is None:
            self.saved_project = project
            self._toast(f"Saved {path.name}.")
        else:
            self._toast(f"Could not save project: {error}")
        self._refresh_document_state()
        if completion: completion({"path": str(path)}, error)
        if after_save and error is None:
            self._guard_edits(after_save)
        return False

    def _undo_project(self, *_: object) -> None:
        if ((getattr(self, '_crop_ratio', None) and self._pending_crop_axis())
                or getattr(getattr(self, 'pan_zoom_editor', None), 'pending', None)
                or getattr(getattr(self, 'straighten_editor', None), 'pending', None)
                or getattr(getattr(self, 'warp_editor', None), 'pending', None)
                or getattr(getattr(self, 'lens_editor', None), 'pending', None)):
            self._apply_project(self.history.current)
            return
        refs = self.history.current.known_refs()
        project = self.history.undo()
        self._apply_project(project, rescan=refs != project.known_refs())

    def _redo_project(self, *_: object) -> None:
        refs = self.history.current.known_refs()
        project = self.history.redo()
        self._apply_project(project, rescan=refs != project.known_refs())

    def _refresh_document_state(self) -> None:
        if not hasattr(self, "window_title"):
            return
        dirty = (self.history.current != self.saved_project or self._pending_crop_axis() is not None
                 or bool(getattr(getattr(self, 'pan_zoom_editor', None), 'pending', None))
                 or bool(getattr(getattr(self, 'straighten_editor', None), 'pending', None))
                 or bool(getattr(getattr(self, 'warp_editor', None), 'pending', None))
                 or bool(getattr(getattr(self, 'lens_editor', None), 'pending', None)))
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
        browsing = self.tabs["Sequences"].get_active()
        self.clip_picker.set_sensitive(bool(self.sequences) if browsing else bool(included_count))
        if hasattr(self, "_checked_filter"):
            self._checked_filter.changed(Gtk.FilterChange.DIFFERENT)
            self.clip_choices.set_model(Gtk.NoSelection.new(self._catalog if browsing else self._checked_catalog))
        if hasattr(self, "timeline_editor"): self.timeline_editor.sync()
        self.selection_summary.set_label(f"{included_count} imported sequences · change inclusion in Import")
        has_source = self.preview_pixbuf is not None
        self.crop_enabled.set_sensitive(has_source)
        self.crop_presets.set_sensitive(has_source)
        if hasattr(self, 'crop_lock'):
            self.crop_lock.set_sensitive(has_source and self.crop_enabled.get_active())
            self.draw_crop_button.set_sensitive(has_source)
            self.save_crop_button.set_sensitive(has_source and self._crop_rect() is not None)
            self._sync_crop_preset()
        for widget in (self.crop_x, self.crop_y, self.crop_width, self.crop_height):
            widget.set_sensitive(has_source and self.crop_enabled.get_active())
        self.retime_speed.set_sensitive(self.retime_enabled.get_active())
        self.retime_preset.set_sensitive(self.retime_enabled.get_active())
        if hasattr(self, 'pan_zoom_editor'): self.pan_zoom_editor.sync()
        if hasattr(self, 'straighten_editor'): self.straighten_editor.sync()
        if hasattr(self, 'warp_editor'): self.warp_editor.sync()
        if hasattr(self, 'lens_editor'): self.lens_editor.sync()

    def _preview_sequence(self) -> Sequence | None:
        index = self._sequence_indices.get(self.active_ref)
        if index is not None and hasattr(self, "export_selection"):
            editing = self.tabs["Framing"].get_active() or self.tabs["Timing"].get_active()
            if editing and not self.export_selection.is_selected(index): return None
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
            self._clear_playback()
            if hasattr(self, "timeline_editor"):
                self.timeline_editor.cancel_resume()
                self.timeline_editor.sync()
            if hasattr(self, '_show_metadata'): self._show_metadata(None)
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
        self._refresh_edit_dots(sequence, settings)
        self.deflicker_editor.set_context(sequence, settings)
        if self.tabs["Timing"].get_active():
            self.timing_info.set_label(f"{sequence.frame_count:,} source frames  ·  {settings.input_fps:g} fps")
            if self.trim_tool.get_active(): self.trim_editor.set_context(sequence, settings)
            elif self.retime_tool.get_active(): self.retime_editor.set_context(sequence, settings)
        self._resolve_preview(sequence, settings)
        frames = self._preview_frames
        count = self._preview_count()
        self._preview_index = max(0, min(self._preview_index, count - 1))
        if self._preview_timing is not None and hasattr(self, "_output_positions"):
            self._output_positions[ref] = (self._preview_index, self._preview_timing.source_index(self._preview_index))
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
        if self.tabs["Sequences"].get_active():
            path = frames[index]
            size = f"{self._preview_file_bytes / (1024 * 1024):.1f} MiB" if self._preview_file_bytes is not None else "—"
            self.sequence_name.set_label(sequence.frames[0].stem)
            self.sequence_range.set_label(f"{sequence.frames[0].stem} – {sequence.frames[-1].stem}   ·   "
                                          f"{count / max(settings.input_fps, 1):.2f} s at {settings.input_fps:g} fps")
            details = (((getattr(self, "_preview_metadata", None) or {}).get("format", "—"), size.strip(" ·"),
                        f"{self._preview_size[0]} × {self._preview_size[1]} px")
                       if self.preview_pixbuf else ("—", "—", "—"))
            for value, text in zip(self.detail_values, details):
                value.set_label(text)
            if self.preview_pixbuf:
                self.preview_label.set_label(f"{path.name}                    Frame {index + 1:03d} / {count}")
        if not (self._playback_cache is not None and self._still_runner and self._thumbnail_active is None):
            self._redraw_viewers()
        if hasattr(self, "timeline_editor"): self.timeline_editor.sync()
        self.preview_slider.set_range(0, max(count - 1, 0))
        if int(self.preview_slider.get_value()) != self._preview_index:
            self.preview_slider.set_value(self._preview_index)

    def _cancel_still_preview(self) -> None:
        if hasattr(self, '_cancel_detail'): self._cancel_detail()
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
            self._preview_metadata = None
            if hasattr(self, '_show_metadata'): self._show_metadata(None)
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
        metadata = None
        try:
            file_bytes = path.stat().st_size
            if not runner._cancelled.is_set():
                metadata = inspect_file(path, cancelled=runner._cancelled.is_set)
        except OSError:
            file_bytes = None
        except (ValueError, RuntimeError, CancelledError):
            pass
        GLib.idle_add(self._still_preview_done, generation, *result, file_bytes, metadata)

    def _still_preview_done(self, generation, pixbuf, size, error, file_bytes=None, metadata=None) -> bool:
        self._still_runner = None
        if generation == self._still_generation:
            if error is None and getattr(self, '_play_requested_index', None) is not None and self._playing:
                self._play_ready = (generation, self._play_requested_index, pixbuf, size, file_bytes, metadata)
                self._play_requested_index = None
                return False
            self.preview_pixbuf = pixbuf
            self._preview_file_bytes = file_bytes
            self._preview_metadata = metadata
            self._show_metadata(metadata)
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
        if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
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
        output_clock = self.tabs["Timing"].get_active() or self.tabs["Framing"].get_active()
        timing = TimingMap(settings, sequence.frame_count) if output_clock else None
        exposure = self._current_exposure()
        exposure_key = self.deflicker_editor._result_key if exposure is not None else None
        # Spatial edits do not change the decoded source or its playback clock.
        clock = TimingMap(Timing.of(settings).apply(RenderSettings(output_fps=settings.output_fps)), sequence.frame_count) if timing else None
        sig = (SequenceRef.of(sequence), sequence.frame_count, clock, exposure_key)
        previous_timing = self._preview_timing
        if self._preview_sig is not None and self._preview_sig[0] == sig[0] and bool(previous_timing) != bool(timing):
            if timing:
                bookmark = getattr(self, "_output_positions", {}).get(sig[0])
                if bookmark and bookmark[1] == self._preview_index:
                    self._preview_index = bookmark[0]
                else:
                    lo, hi = 0, timing.moving_frames - 1
                    while lo < hi:
                        mid = (lo + hi) // 2
                        if timing.source_index(mid) < self._preview_index: lo = mid + 1
                        else: hi = mid
                    self._preview_index = lo
            else:
                self._preview_index = previous_timing.source_index(min(self._preview_index, previous_timing.output_frames - 1))
        self._preview_timing = timing
        if self._playback_cache is not None:
            self._playback_cache.timing = timing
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
        editor = getattr(self, "timeline_editor", None)
        if editor and editor.timeline and self._preview_timing is not None:
            editor.to_sequence_start()
            return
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

    def _show_metadata(self, metadata):
        if not hasattr(self, 'metadata_grid'): return
        if metadata == getattr(self, '_shown_metadata', None): return
        self._shown_metadata = metadata
        self.metadata_grid.remove_all()
        fields = (('bit_depth', 'Bit depth'), ('color_space', 'Color'), ('icc_profile', 'ICC profile'),
                  ('camera', 'Camera'), ('lens', 'Lens'), ('focal_length', 'Focal length'),
                  ('captured_at', 'Captured'), ('exposure_time', 'Exposure'), ('aperture', 'Aperture'),
                  ('iso', 'ISO'), ('orientation', 'Orientation tag'), ('transparency', 'Transparency'),
                  ('page_count', 'TIFF pages'), ('image_count', 'Embedded images'), ('animation_frames', 'Animation frames'))
        for key, title in fields:
            if not metadata or key not in metadata: continue
            value = metadata[key]
            value = _display_metadata(key, value)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            box.append(Gtk.Label(label=title, xalign=0, css_classes=['dim-label']))
            label = Gtk.Label(label=str(value), xalign=0, ellipsize=3, max_width_chars=28)
            label.set_tooltip_text(str(value)); box.append(label)
            self.metadata_grid.append(box)
        if metadata and any(metadata.get(key, 0) > 1 for key in ('page_count', 'image_count', 'animation_frames')):
            self.metadata_grid.append(Gtk.Label(label='Additional pages/images are metadata only.', wrap=True,
                                               xalign=0, css_classes=['dim-label']))

    def _viewer_controls(self, area, source=False):
        row = Gtk.Box(spacing=3, halign=Gtk.Align.CENTER, css_classes=["viewer-zoom"])
        for label, action, tip in [('Fit', 'fit', 'Fit image to viewer'), ('−', .5, 'Zoom out'),
                                   ('+', 2, 'Zoom in')]:
            button = Gtk.Button(label=label, tooltip_text=tip)
            button.connect('clicked', lambda _b, action=action: self._viewer_zoom(area, action))
            row.append(button)
        if source:
            button = Gtk.Button(label='1:1', tooltip_text='Inspect stored source pixels at 1:1')
            button.connect('clicked', lambda *_: self._viewer_zoom(area, 'actual'))
            row.append(button)
        label = Gtk.Label(label='Fit', hexpand=True, xalign=1, css_classes=['dim-label'])
        area.view_label = label
        area.set_focusable(True)
        area.set_tooltip_text('Middle-drag to pan. Use + / − to zoom, F to fit, arrow keys to pan.')
        pan = Gtk.GestureDrag(button=2)
        pan.connect('drag-begin', lambda _g, _x, _y: self._viewer_pan_begin(area))
        pan.connect('drag-update', lambda _g, dx, dy: self._viewer_pan(area, dx, dy))
        pan.connect('drag-end', lambda *_: self._queue_detail())
        area.add_controller(pan)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', lambda _c, key, _code, _state: self._viewer_key(area, key))
        area.add_controller(keys)
        return row

    def _viewer_enabled(self):
        return self.tabs['Sequences'].get_active() or self.tabs['Framing'].get_active()

    def _viewer_zoomable(self):
        # Timing previews zoom and pan too, but never load 1:1 source tiles: they show corrected output.
        return self._viewer_enabled() or (self.tabs['Timing'].get_active() and not self.trim_tool.get_active())

    def _viewer_geometry(self, area, width, height, image_width, image_height):
        framing = self.tabs['Framing'].get_active()
        if not self._viewer_zoomable():
            return fit_image(width, height, image_width, image_height)
        return self._viewports.get(area, Viewport()).transform(width, height, image_width, image_height)

    def _update_view_labels(self):
        # Resizing labels while GTK snapshots the viewer can invalidate the controls' render nodes.
        for area in (self.preview_area, self.output_area):
            view = self._viewports.get(area, Viewport())
            label = 'Fit' if not view.scale else f'{view.scale * 100:.0f}%'
            if area is self.preview_area and view.scale >= 1 and self._viewer_enabled():
                label += ' · ' + ('Reduced corrected preview' if self._corrected_source() else self._detail_error or ('Source pixels' if self._detail_tiles else 'Loading detail…'))
            if area.view_label.get_text() != label:
                area.view_label.set_label(label)

    def _viewer_bounds(self, area):
        if self.tabs['Framing'].get_active():
            settings = stage_settings(self._settings(), self.framing_tool.get_active_id(), output=area is self.output_area)
            try: return framing_domain(settings, self._preview_size)[2:]
            except ValueError: pass  # an out-of-source crop is a valid edit; save/export report it
        return self._preview_size

    def _viewer_zoom(self, area, action):
        if self.preview_pixbuf is None or not self._viewer_zoomable(): return
        self.play_button.set_active(False)
        self._cancel_detail()
        view = self._viewports.setdefault(area, Viewport())
        if action == 'fit': view.scale = 0
        elif action == 'actual': view.scale = 1
        else: view.zoom(action, area.get_width(), area.get_height(), *self._viewer_bounds(area))
        self._redraw_viewers(); self._queue_detail()

    def _viewer_pan_begin(self, area):
        area.grab_focus()
        self._pan_last = (0, 0)
        self.play_button.set_active(False)

    def _viewer_pan(self, area, dx, dy):
        if self.preview_pixbuf is None or not self._viewer_zoomable(): return
        previous = getattr(self, '_pan_last', (0, 0)); self._pan_last = (dx, dy)
        view = self._viewports.setdefault(area, Viewport())
        view.pan(dx - previous[0], dy - previous[1], area.get_width(), area.get_height(), *self._viewer_bounds(area))
        self._cancel_detail(); self._redraw_viewers()

    def _viewer_key(self, area, key):
        if area is self.output_area and self.warp_editor.visible() and self.warp_editor.key(key): return True
        if area is self.preview_area and self.straighten_editor.visible() and self.straighten_editor.key(key): return True
        if not self._viewer_zoomable(): return False
        actions = {Gdk.KEY_f: 'fit', Gdk.KEY_F: 'fit', Gdk.KEY_plus: 2, Gdk.KEY_equal: 2, Gdk.KEY_minus: .5}
        if key in actions: self._viewer_zoom(area, actions[key]); return True
        moves = {Gdk.KEY_Left: (40, 0), Gdk.KEY_Right: (-40, 0), Gdk.KEY_Up: (0, 40), Gdk.KEY_Down: (0, -40)}
        if key in moves:
            self._viewer_pan_begin(area); self._viewer_pan(area, *moves[key]); self._queue_detail(); return True
        return False

    def _cancel_detail(self):
        self._detail_generation += 1
        self._detail_key = None
        self._detail_tiles = ()
        self._detail_error = None
        if self._detail_timeout:
            GLib.source_remove(self._detail_timeout); self._detail_timeout = None
        if self._detail_runner: self._detail_runner.cancel()

    def _queue_detail(self):
        if not self._detail_timeout and not self._closed:
            self._detail_timeout = GLib.timeout_add(120, self._start_detail)

    def _start_detail(self):
        self._detail_timeout = None
        if (self._closed or self._rendering or self._playing or self._corrected_source() or not self._viewer_enabled()
                or not self.preview_pixbuf or not self._preview_path): return False
        if self._still_runner or self._detail_runner:
            self._queue_detail(); return False
        area = self.preview_area
        size = self._preview_size
        transform = self._viewer_geometry(area, area.get_width(), area.get_height(), *size)
        tiles = visible_tiles(area.get_width(), area.get_height(), *size, transform)
        if not tiles and transform[2] >= 1:
            self._detail_error = 'Reduced preview; zoom in for detail'
            self._update_view_labels()
        key = (self._preview_path, tiles)
        if not tiles or key == self._detail_key: return False
        self._detail_key = key
        runner = self._detail_runner = FFmpegRunner()
        try:
            self._submit_image_work(self._detail_worker, self._detail_generation, key, runner)
        except RuntimeError as error:
            self._detail_done(self._detail_generation, (), str(error))
        return False

    def _detail_worker(self, generation, key, runner):
        result, error = [], None
        try:
            folder = self._preview_cache_root() / 'stills'; folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='detail-', dir=folder) as temporary:
                for index, rect in enumerate(key[1]):
                    if runner._cancelled.is_set(): break
                    output = Path(temporary) / f'{index}.png'
                    with DECODE_LOCK:
                        code = runner.run(preview_region_command(key[0], output, rect))
                    if code or runner._cancelled.is_set(): raise ValueError('Source inspection cancelled or unavailable')
                    _, width, height = GdkPixbuf.Pixbuf.get_file_info(str(output))
                    if (width, height) != rect[2:]: raise ValueError('Source inspection dimensions changed')
                    result.append((rect, GdkPixbuf.Pixbuf.new_from_file(str(output))))
        except Exception as failure:
            error = str(failure)
        GLib.idle_add(self._detail_done, generation, result, error)

    def _detail_done(self, generation, result, error):
        self._detail_runner = None
        if generation == self._detail_generation and not self._closed:
            self._detail_tiles = tuple((rect, Gdk.Texture.new_for_pixbuf(pixels)) for rect, pixels in result) if not error else ()
            self._detail_error = 'Detail unavailable' if error else None
            self._update_view_labels()
            self.preview_area.queue_draw()
        return False

    def _sync_viewport_headers(self):
        if not hasattr(self, 'source_frame_info'): return
        source_count = len(self._preview_frames)
        if not source_count:
            self.source_frame_info.set_label('Choose a sequence')
            self.output_frame_info.set_label('')
            return
        source_index = self._source_preview_index(self._preview_index)
        output_count = self._preview_count()
        duration = self._preview_timing.duration if self._preview_timing else source_count / max(self._settings().input_fps, .1)
        output = f'Output frame {self._preview_index + 1} of {output_count} · {duration:g} s'
        self.output_frame_info.set_label(output)
        self.source_frame_info.set_label(output if self.tabs['Timing'].get_active() else f'Source frame {source_index + 1} of {source_count}')
        message = self.preview_label.get_text()
        self.source_frame_info.set_tooltip_text(message)
        if message.startswith(('Preparing', 'Buffering', 'Loading', 'Choose')) or message == self._still_error:
            self.source_frame_info.set_label(message)

    def _redraw_viewers(self) -> None:
        if hasattr(self, 'retime_editor'):
            self.retime_editor.update_playhead(self._source_preview_index(self._preview_index))
        if self.tabs['Framing'].get_active():
            self.source_heading.set_label('Source')
        self._update_view_labels()
        self._sync_viewport_headers()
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
                source_w, source_h = self._viewer_bounds(self.preview_area)
                w, h = self._viewer_bounds(self.output_area)
                self.source_dimensions.set_label(f"— {source_w} × {source_h} px")
                self.output_dimensions.set_label(f"— {w} × {h} px")
            else:
                self.source_dimensions.set_label("")
                self.output_dimensions.set_label("")
        if hasattr(self, 'pan_zoom_editor'): self.pan_zoom_editor.sync()
        if hasattr(self, 'straighten_editor'): self.straighten_editor.sync()
        if hasattr(self, 'warp_editor'): self.warp_editor.sync()
        if hasattr(self, 'lens_editor'): self.lens_editor.sync()

    def _corrected_source(self):
        if not self.tabs['Framing'].get_active(): return False
        settings = stage_settings(self._settings(), self.framing_tool.get_active_id())
        return (settings.crop_enabled or settings.straighten_enabled or settings.pan_zoom_enabled
                or settings.warp_enabled or settings.lens_profile is not None or settings.lens_manual_enabled)

    def _framing_source_geometry(self, area, width, height):
        settings = stage_settings(self._settings(), self.framing_tool.get_active_id())
        ox, oy, w, h = framing_domain(settings, self._preview_size)
        x, y, scale = self._viewer_geometry(area, width, height, w, h)
        return x - ox * scale, y - oy * scale, scale

    def _lens_active(self):
        return self._lens.lens_profile is not None or (self._lens.lens_manual_enabled and self._lens.lens_manual_amount != 0)

    def _lens_error(self,settings=None):
        if self.preview_pixbuf is not None:
            try: validate_lens(settings or self._settings(),self._preview_size,metadata=self._preview_metadata or {})
            except ValueError as error:return str(error)
        return None

    def _warp_active(self):
        return self._warp.warp_enabled and self._warp.warp_influence > 0 and bool(self._warp.warp_points)

    def _warp_error(self):
        if self.preview_pixbuf is not None:
            try: validate_warp(self._settings(), self._preview_size)
            except ValueError as error: return str(error)
        return None

    def _straighten_error(self):
        if self.preview_pixbuf is not None:
            try: validate_straighten(self._settings(), self._preview_size)
            except ValueError as error: return str(error)
        return None

    def _framing_error(self):
        return self._lens_error() or self._straighten_error() or self._warp_error() or self._pan_zoom_error()

    def _pan_zoom_error(self):
        if not self._pan_zoom.pan_zoom_enabled or self.preview_pixbuf is None: return None
        try: validate_pan_zoom(self._settings(), self._preview_size)
        except ValueError as error: return str(error)
        return None

    def _output_rect(self):
        if self._pan_zoom.pan_zoom_enabled and self.preview_pixbuf is not None:
            if self._pan_zoom_error(): return None
            sequence = self._preview_sequence()
            if sequence:
                settings = self._settings()
                timing = TimingMap(settings, sequence.frame_count)
                return pan_zoom_rect(settings, min(self._preview_index, timing.output_frames - 1), timing.moving_frames)
        return self._crop_rect()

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
        name = next(name for name, ratio in CROP_BUILTINS.items() if ratio == (rw, rh))
        self._apply_crop_preset(name)

    def _apply_crop_preset(self, name):
        if self.preview_pixbuf is None or self.active_ref is None: return
        try:
            crop = apply_crop_preset(self.history, self.active_ref, name, bounds=self._preview_size)
            self._selected_crop_preset = (name, crop, name not in CROP_BUILTINS)
            self._apply_project(self.history.current)
            self.crop_preset_editor.set_visible(False)
        except (OSError, ValueError) as error:
            self._toast(f"Could not apply crop preset: {error}")

    def _crop_numeric(self, axis):
        if self._applying_project or self.active_ref is None or not self.crop_enabled.get_active(): return True
        if self._crop_ratio is None:
            self._commit_project_from_ui(); return True
        current = self.history.current.settings_for(self.active_ref)
        try:
            rect = (current.crop_x, current.crop_y, current.crop_width, current.crop_height)
            if axis in ('width', 'height'):
                value = _optional_int(getattr(self, 'crop_' + axis).get_text())
                if value is None: raise ValueError('A locked crop needs explicit width and height.')
                if value != getattr(current, 'crop_' + axis):
                    rect = resize_rect(rect, None, axis, value, self._crop_ratio)
            else:
                x, y, w, h = rect
                if axis == 'x': x = self.crop_x.get_value_as_int()
                else: y = self.crop_y.get_value_as_int()
                rect = (max(0, x), max(0, y), w, h)
            self._set_crop(rect)
            self._commit_project_from_ui()
            return True
        except (ValueError, TypeError) as error:
            self._apply_project(self.history.current)
            self._toast(str(error))
            return False

    def _pending_crop_axis(self):
        if (not getattr(self, '_crop_ratio', None) or self._applying_project or self.active_ref is None
                or not self.crop_enabled.get_active()):
            return None
        current = self.history.current.settings_for(self.active_ref)
        return next((axis for axis in ('width', 'height')
                     if getattr(self, 'crop_' + axis).get_text() != str(getattr(current, 'crop_' + axis) or '')), None)

    def _finish_crop_entry(self):
        for name in ('pan_zoom_editor', 'straighten_editor', 'warp_editor', 'lens_editor'):
            editor = getattr(self, name, None)
            if editor and not editor.finish_entry(): return False
        axis = self._pending_crop_axis()
        return self._crop_numeric(axis) if axis else True

    def _crop_lock_toggled(self):
        if self._applying_project or self._syncing_crop: return
        try:
            rect = self._crop_rect()
            if rect is None: raise ValueError('Draw a crop before locking its ratio.')
            self._crop_ratio = normalize_ratio(rect[2:]) if self.crop_lock.get_active() else None
            self._selected_crop_preset = None
            self._commit_project_from_ui()
        except ValueError as error:
            self._toast(str(error)); self._sync_crop_preset()

    def _free_crop(self):
        self._crop_ratio = None
        self._selected_crop_preset = None
        self._commit_project_from_ui()

    def _begin_draw_crop(self):
        self._draw_crop = True
        self.preview_area.grab_focus()
        self._toast('Drag on Source to draw a new crop.')

    def _sync_crop_preset(self):
        if not hasattr(self, 'crop_preset_label'): return
        crop = Crop.of(self._settings())
        selected = self._selected_crop_preset
        ratio = crop.crop_ratio
        label = f"Custom · {ratio[0]}:{ratio[1]}" if ratio else 'Free crop'
        if selected:
            label = selected[0] + (' (modified)' if crop != selected[1] else '')
        self.crop_preset_label.set_label(label)
        self.crop_presets.set_tooltip_text(label)
        self._syncing_crop = True
        try: self.crop_lock.set_active(ratio is not None)
        finally: self._syncing_crop = False
        updating = selected and selected[2] and self.crop_preset_name.get_text().strip() == selected[0]
        self.save_crop_named.set_label('Update preset' if updating else 'Save preset')

    def _refresh_crop_presets(self):
        rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        free = Gtk.Button(label='Free crop', css_classes=['flat'])
        free.connect('clicked', lambda *_: (self.crop_preset_popover.popdown(), self._free_crop()))
        rows.append(free)
        rows.append(Gtk.Label(label='Built-in', xalign=0, css_classes=['dim-label']))
        def choice(name, saved=False):
            row = Gtk.Box(spacing=8)
            button = Gtk.Button(label=name, hexpand=True, css_classes=['flat'])
            button.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            button.get_child().set_max_width_chars(30)
            button.set_tooltip_text(name)
            button.connect('clicked', lambda *_: (self.crop_preset_popover.popdown(), self._apply_crop_preset(name)))
            row.append(button)
            if saved:
                remove = Gtk.Button(icon_name='user-trash-symbolic', tooltip_text=f'Remove {name}')
                remove.connect('clicked', lambda *_: (self.crop_preset_popover.popdown(), self._remove_crop_preset(name)))
                row.append(remove)
            rows.append(row)
        for name in CROP_BUILTINS: choice(name)
        rows.append(Gtk.Separator())
        rows.append(Gtk.Label(label='Saved', xalign=0, css_classes=['dim-label']))
        try:
            saved = list_crop_presets()
            for item in saved: choice(item['name'], True)
            if not saved: rows.append(Gtk.Label(label='No saved presets', css_classes=['dim-label']))
        except (OSError, ValueError) as error:
            rows.append(Gtk.Label(label=f'Could not read presets: {error}', wrap=True))
        self.crop_preset_popover.set_child(Gtk.ScrolledWindow(width_request=300, max_content_height=320, propagate_natural_height=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, child=rows))

    def _edit_crop_preset(self):
        selected = self._selected_crop_preset
        self.crop_preset_name.set_text(selected[0] if selected and selected[2] else '')
        self.crop_preset_editor.set_visible(True)
        self.crop_preset_name.grab_focus()

    def _save_crop_preset(self):
        if not self._finish_crop_entry(): return
        name = self.crop_preset_name.get_text().strip()
        try:
            selected = self._selected_crop_preset
            overwrite = bool(selected and selected[2] and selected[0] == name)
            save_clip_crop_preset(self.history, self.active_ref, name, overwrite=overwrite, bounds=self._preview_size)
            self._selected_crop_preset = (name, Crop.of(self.history.current.settings_for(self.active_ref)), True)
            self.crop_preset_editor.set_visible(False)
            self._sync_crop_preset()
            self._toast(f'Saved {name}.')
        except (OSError, ValueError) as error:
            self._toast(f'Could not save crop preset: {error}')

    def _remove_crop_preset(self, name):
        try:
            self._removed_crop_preset = (name, remove_crop_preset(name))
            if self._selected_crop_preset and self._selected_crop_preset[0] == name:
                self._selected_crop_preset = None
            self.undo_crop_removal.set_visible(True)
            self._sync_crop_preset()
            self._toast(f'Removed {name}. Applied framing is unchanged.')
        except (OSError, ValueError) as error:
            self._toast(f'Could not remove crop preset: {error}')

    def _undo_crop_preset_removal(self):
        if self._removed_crop_preset is None: return
        name, contents = self._removed_crop_preset
        try:
            restore_crop_preset(name, contents)
            self._removed_crop_preset = None
            self.undo_crop_removal.set_visible(False)
            self._toast(f'Restored {name}.')
        except (OSError, ValueError) as error:
            self._toast(f'Could not restore crop preset: {error}')

    def _crop_begin(self, _gesture, sx: float, sy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._begin(_gesture, sx, sy)
        if self.pan_zoom_editor.visible(): return self.pan_zoom_editor.begin(sx, sy)
        if self.straighten_editor.visible(): return self.straighten_editor.begin(sx, sy)
        self._drag = None
        if self.warp_editor.visible() or self.lens_editor.visible(): return
        if not self.tabs["Framing"].get_active() or self.preview_pixbuf is None:
            return
        if not self._finish_crop_entry(): return
        self.preview_area.grab_focus()
        bounds = self._preview_size
        ox, oy, scale = self._viewer_geometry(self.preview_area, self.preview_area.get_width(), self.preview_area.get_height(), *bounds)
        if min(bounds) < 2 or scale <= 0:
            return
        x, y = round((sx - ox) / scale), round((sy - oy) / scale)
        if 0 <= x <= bounds[0] and 0 <= y <= bounds[1]:
            rect = self._crop_rect()
            self._drag = ("draw" if self._draw_crop else hit_test(rect, x, y, 8 / scale)), rect, (x, y), bounds, scale
            self.play_button.set_active(False)

    def _crop_update(self, _gesture, dx: float, dy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._move(_gesture, dx, dy)
        if self.pan_zoom_editor.visible(): return self.pan_zoom_editor.move(dx, dy)
        if self.straighten_editor.visible(): return self.straighten_editor.move(dx, dy)
        if self._drag is None or (abs(dx) < 1 and abs(dy) < 1):
            return
        mode, rect, start, bounds, scale = self._drag
        end = start[0] + round(dx / scale), start[1] + round(dy / scale)
        try:
            left, top, w, h = drag_rect(mode, rect, start, end, bounds, ratio=self._crop_ratio)
        except ValueError:
            return
        # Even dimensions work at original size with the default H.264 encoder.
        if mode != "move" and self._crop_ratio is None:
            if mode != "draw" and "w" in mode:
                left += w % 2
            if "n" in mode:
                top += h % 2
            w, h = w - w % 2, h - h % 2
        self._set_crop((left, top, w, h))

    def _crop_end(self, gesture, dx: float, dy: float) -> None:
        if self._deflicker_visible(): return self.deflicker_editor._end(gesture, dx, dy)
        if self.pan_zoom_editor.visible(): return self.pan_zoom_editor.end(dx, dy)
        if self.straighten_editor.visible(): return self.straighten_editor.end(dx, dy)
        if self._drag is not None:
            self._crop_update(gesture, dx, dy)
            self._drag = None
            self._draw_crop = False
            self._commit_project_from_ui()

    def _snapshot_preview(self, area, snapshot, width, height):
        bounds = Graphene.Rect().init(0, 0, width, height)
        background = Gdk.RGBA(); background.parse('#141414')
        snapshot.append_color(background, bounds)
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            self._preview_texture = self._texture_pixbuf = None
            self._warp_preview.clear(); self._warp_preview_before.clear()
            return
        if self._texture_pixbuf is not pixbuf:
            pixel_format = Gdk.MemoryFormat.R8G8B8A8 if pixbuf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
            self._preview_texture = Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(),
                                                        pixel_format, pixbuf.read_pixel_bytes(), pixbuf.get_rowstride())
            self._texture_pixbuf = pixbuf
        image_width, image_height = self._preview_size
        framing = self.tabs['Framing'].get_active()
        source = self.tabs['Sequences'].get_active() or (framing and area is self.preview_area) or self._deflicker_visible()
        # "Before" shows the current tool's input in the Output viewer, without editing overlays.
        comparing = framing and area is self.output_area and self._comparing()
        source = source or comparing
        tool = self.framing_tool.get_active_id() if framing else None
        settings = self._settings()
        display_settings = stage_settings(settings, tool, output=not source) if framing else (
            stage_settings(settings, 'lens') if source else settings)
        lens_applied = display_settings.lens_profile is not None or display_settings.lens_manual_enabled
        straightened, warped = display_settings.straighten_enabled, display_settings.warp_enabled
        corrected = lens_applied or straightened or warped or display_settings.pan_zoom_enabled
        if lens_applied and self._lens_error(display_settings): return
        if warped and self._warp_error(): return
        if straightened and self._straighten_error(): return
        if display_settings.pan_zoom_enabled and self._pan_zoom_error(): return
        try: ox, oy, rw, rh = framing_domain(display_settings, self._preview_size)
        except ValueError: return  # out-of-source framing: nothing valid to draw, the edit itself stays
        rect = self._crop_rect() if framing and source and tool == 'crop' else None
        canvas_w, canvas_h = rw, rh
        x, y, scale = self._viewer_geometry(area, width, height, canvas_w, canvas_h)
        sx = sy = scale
        snapshot.push_clip(bounds)
        snapshot.push_clip(Graphene.Rect().init(x, y, canvas_w * scale, canvas_h * scale))
        if corrected:
            h = straighten_matrix(display_settings, self._preview_size)
            self._warp_preview.append(snapshot, area, self._preview_texture, display_settings, self._preview_size,
                                      h, sx,sy,x-ox*sx,y-oy*sy,
                                      pan_rect=self._output_rect() if display_settings.pan_zoom_enabled else None)
        else:
            snapshot.append_texture(self._preview_texture, Graphene.Rect().init(
                x - ox * sx, y - oy * sy, image_width * sx, image_height * sy))
        if area is self.preview_area and self._viewer_enabled() and not corrected:
            for (tx, ty, tw, th), texture in self._detail_tiles:
                snapshot.append_texture(texture, Graphene.Rect().init(x + (tx-ox) * scale, y + (ty-oy) * scale, tw * scale, th * scale))
            self._queue_detail()
        snapshot.pop()
        if comparing:
            snapshot.pop(); return
        if framing and area is self.output_area and self._splitting():
            self._paint_split(snapshot, area, settings, tool, x, y, canvas_w * scale, canvas_h * scale)
        if framing and source and self.straighten_editor.visible():
            self.straighten_editor.draw(snapshot.append_cairo(bounds), width, height)
        elif framing and source and self.pan_zoom_editor.visible():
            self.pan_zoom_editor.draw(snapshot.append_cairo(bounds), width, height)
        elif framing and source and rect and tool == 'crop':
            key = (width, height, self._preview_size, rect, x, y, scale)
            if self._framing_overlay_key != key:
                overlay = Gtk.Snapshot()
                self._draw_preview(area, overlay.append_cairo(bounds), width, height)
                self._framing_overlay = overlay.to_node()
                self._framing_overlay_key = key
            snapshot.append_node(self._framing_overlay)
        elif self.tabs['Timing'].get_active():
            self._draw_preview(area, snapshot.append_cairo(bounds), width, height)
        if framing and not source and self.warp_editor.visible():
            self.warp_editor.draw(snapshot.append_cairo(bounds), width,height)
        if framing and not source and self.lens_editor.visible():
            self.lens_editor.draw_grid(snapshot.append_cairo(bounds), x,y,canvas_w*scale,canvas_h*scale)
        if framing and not source and self.straighten_editor.visible():
            self.straighten_editor.draw_grid(snapshot.append_cairo(bounds), x,y,canvas_w*scale,canvas_h*scale)
        if not source and (framing or self.tabs['Timing'].get_active()) and any(self._guides.values()):
            self._draw_guides(snapshot.append_cairo(bounds), x, y, canvas_w * scale, canvas_h * scale)
        snapshot.pop()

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
        offset_x, offset_y, scale = self._viewer_geometry(_area, width, height, region_w, region_h)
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
        text = f"{pixbuf_w} × {pixbuf_h} · {fps} fps"
        ctx.select_font_face("Sans")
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
            if hasattr(self, "timeline_editor"): self.timeline_editor.cancel_resume()
            if self._playback_building or self._playback_pending is not None:
                self.play_button.set_active(False)
            self._preview_index = value
            self._update_preview()

    def _step_preview(self, direction: int) -> None:
        editor = getattr(self, "timeline_editor", None)
        if editor and editor.timeline and getattr(self, '_play_all', False) and self._preview_timing is not None:
            editor.seek((editor.position + direction) % editor.timeline.output_frames)
            return
        count = self._preview_count()
        if not count:
            return
        self._preview_index = (self._preview_index + direction) % count
        self._update_preview()

    def _set_play_all(self, active):
        self._play_all = bool(active)
        if hasattr(self, 'play_all_button'):
            self._syncing_play_all = True
            try: self.play_all_button.set_active(self._play_all)
            finally: self._syncing_play_all = False

    def _toggle_play_all(self, button):
        if self._syncing_play_all: return
        active = button.get_active()
        self._set_play_all(active)
        self.timeline_editor._resuming = True
        try:
            self.play_button.set_active(active)
        finally: self.timeline_editor._resuming = False

    def _toggle_preview_playback(self) -> None:
        if hasattr(self, "timeline_editor") and self.play_button.get_active() and not self.timeline_editor._resuming:
            self.timeline_editor.cancel_resume()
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
            if hasattr(self, '_cancel_detail'): self._cancel_detail()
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
        if self._combined_boundary(): return
        if self._play_ready is not None or self._still_runner or not self._preview_frames:
            return
        index = (self._preview_index + 1) % self._preview_count()
        self._request_still_preview(self._preview_frames[self._source_preview_index(index)], play_index=index)

    def _present_playback_frame(self):
        _generation, self._preview_index, self.preview_pixbuf, self._preview_size, self._preview_file_bytes, self._preview_metadata = self._play_ready
        self._show_metadata(self._preview_metadata)
        self._play_ready = None
        self._play_wait_label = None
        self._preview_path = self._preview_frames[self._source_preview_index(self._preview_index)]
        self._update_preview()
        self._queue_playback_frame()

    def _combined_boundary(self):
        editor = getattr(self, "timeline_editor", None)
        return bool(editor and editor.timeline and self._preview_timing is not None
                    and getattr(self, '_play_all', False) and len(editor.timeline.spans) > 1
                    and any(s.reference == self.active_ref for s in editor.timeline.spans)
                    and self._preview_index + 1 >= self._preview_timing.output_frames)

    def _play_preview_tick(self, _widget=None, clock=None) -> bool:
        if not self._playing:
            self._play_source = None
            return False
        if self._playback_pending is not None or self._playback_building:
            return True
        now = clock.get_frame_time() if clock is not None else GLib.get_monotonic_time()
        if self._combined_boundary() and now >= self._play_next:
            if self.timeline_editor.boundary():
                self._play_source = None
                return False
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
        fps = self.output_fps.get_value() if self._preview_timing is not None else self.input_fps.get_value()
        interval = 1_000_000 / max(fps, 1)
        # Missed deadlines restart cadence; do not burst frames to catch up after buffering.
        self._play_next = self._play_next + interval if now - self._play_next < interval else now + interval
        if self._playback_cache is not None:
            self._present_playback_frame()
        else:
            self._step_preview(1)
        return True

    def _clear_playback(self):
        if hasattr(self, '_warp_preview'): self._warp_preview.clear(); self._warp_preview_before.clear()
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

    def _render_finished(self, message: str = "Render queue finished.", result=None) -> bool:
        completion = getattr(self, "_export_completion", None)
        self._export_completion = None
        cancelled = self._cancel_requested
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
            self._refresh_delivery()
        completed = [Path(path) for path in getattr(result, "completed", None) or ()]
        if completed and not cancelled:
            folder = completed[0].parent
            toast = Adw.Toast(title=message, button_label="Show in folder")
            toast.connect("button-clicked", lambda *_: self._open_folder(folder))
            self.toast_overlay.add_toast(toast)
            if read_preferences(settings=self.settings_store)["values"].get("open-folder-after-export"):
                self._open_folder(folder)
        else:
            self._toast(message)
        self._start_still_preview()
        if completion:
            summary = asdict(result) if result is not None else {"success": False, "cancelled": cancelled, "message": message}
            summary = {key: [str(path) for path in value] if key in {"completed", "planned"} else str(value) if key == "failed" and value is not None else value for key, value in summary.items()}
            completion(summary, None)
        return False

    def _refresh_preferences(self):
        values = read_preferences(settings=self.settings_store)['values']
        for button, symbol, label in self._toolbar_buttons:
            if values['toolbar-labels']:
                button.set_label(label)
            elif button.get_child() is not symbol:
                button.set_child(symbol)
        if values['show-hardware-meters']: self._update_monitoring()  # reads now and shows only real values
        else: self.monitor_label.set_visible(False)
        for check, key in ((self.guide_thirds, 'guide-thirds'), (self.guide_safe, 'guide-safe-area')):
            if key in values and values[key] != getattr(self, '_guide_defaults', {}).get(key):
                check.set_active(values[key])  # a changed default applies now; session toggles otherwise stay
        self._guide_defaults = {key: values.get(key) for key in ('guide-thirds', 'guide-safe-area')}
        self._redraw_viewers()

    def _show_preferences(self, *_: object) -> None:
        if self._preferences_window is None:
            self._preferences_window = PreferencesWindow(self)
        self._preferences_window.present()

    def _remember_folder(self, key, path):
        if not self.settings_store: return
        try:
            update_preferences({key:path}, settings=self.settings_store)
        except (OSError, ValueError, RuntimeError) as error:
            self._toast(f'Could not remember folder: {error}')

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
                    self._remember_folder(key, folder.get_path())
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
        peak = f" · peaks CPU {_fmt(self._peak_cpu)}, Memory {_fmt(self._peak_mem)}, GPU {_fmt(self._peak_gpu)}" if self._rendering else ""
        readings = [f"{name} {_fmt(value)}" for name, value in
                    (("CPU", cpu_value), ("Memory", mem_value), (f"GPU {gpu_name}" if gpu_name else "GPU", gpu_value)) if value is not None]
        self.monitor_label.set_label(" · ".join(readings) + peak if readings else "Hardware readings unavailable")
        self.monitor_label.set_visible(show_hardware)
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
            self.log_scroll.set_tooltip_text("Render log · last 2,000 lines")
        return False

    def _open_folder(self, folder: Path) -> None:
        launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(folder)))
        launcher.launch(self, None, lambda source, result: self._folder_opened(source, result))

    def _folder_opened(self, launcher, result) -> None:
        try: launcher.launch_finish(result)
        except GLib.Error as error: self._toast(f"Could not open the folder: {error.message}")

    def _toast(self, message: str) -> bool:
        # Show only the latest message: Adw queues toasts, so repeated errors (e.g. per drag motion) never drain.
        previous = getattr(self, '_last_toast', None)
        if previous is not None:
            if previous.get_title() == message and getattr(self, '_last_toast_live', False):
                return False
            previous.dismiss()
        toast = Adw.Toast(title=message)
        toast.connect('dismissed', lambda t: setattr(self, '_last_toast_live', False) if t is self._last_toast else None)
        self._last_toast, self._last_toast_live = toast, True
        self.toast_overlay.add_toast(toast)
        return False


def _register_hang_dump() -> Path | None:
    """`pkill -USR1 -f timelapse_maker` appends every thread's stack to the cache dump (stderr if unwritable)."""
    import faulthandler, signal
    try:
        path = Path(GLib.get_user_cache_dir()) / "timelapse-maker" / "hang-dump.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        # The handler writes to this descriptor from the signal; it stays open for the process lifetime.
        global _HANG_DUMP
        _HANG_DUMP = path.open("a")
        import time
        print(f"--- pid {os.getpid()} started {time.strftime('%Y-%m-%d %H:%M:%S')}", file=_HANG_DUMP, flush=True)
        faulthandler.register(signal.SIGUSR1, file=_HANG_DUMP, all_threads=True)
        return path
    except OSError:
        faulthandler.register(signal.SIGUSR1, all_threads=True)
        return None


def _validate_source_crops(project: Project, sequences: list[Sequence]) -> None:
    def dimensions(path):
        info, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
        return (width, height) if info else None
    validate_project_sources(project, sequences, dimensions=dimensions)


def _panel() -> Gtk.Box:
    return Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_top=16, margin_bottom=16,
                   margin_start=16, margin_end=16)


def _entry(placeholder: str) -> Gtk.Entry:
    entry = Gtk.Entry()
    entry.set_placeholder_text(placeholder)
    return entry


def _display_metadata(key: str, value) -> str:
    """Presentation-only formatting; metadata values stay unchanged for CLI/MCP."""
    if isinstance(value, bool): return 'Yes' if value else 'No'
    text = str(value)
    if key == 'captured_at' and re.fullmatch(r'\d{4}:\d{2}:\d{2} .*', text):
        return text[:10].replace(':', '-') + text[10:]
    if key == 'exposure_time' and text.endswith(' s'):
        try: seconds = float(text[:-2])
        except ValueError: return text
        return f'1/{round(1 / seconds):g} s' if 0 < seconds < 0.5 else text
    if key == 'aperture':
        try: return f'f/{float(text):g}'
        except ValueError: return text
    return text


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
    return preference_store()


def _settings_get_bool(settings: Gio.Settings | None, key: str, default: bool) -> bool:
    try:
        # GSettings aborts on unknown keys, so an older installed schema must fall back to the default.
        return settings.get_boolean(key) if settings and settings.props.settings_schema.has_key(key) else default
    except Exception:
        return default


def _settings_set_bool(settings: Gio.Settings | None, key: str, value: bool) -> None:
    try:
        if settings:
            update_preferences({key:value}, settings=settings)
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
    _register_hang_dump()
    app = TimelapseMaker()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
