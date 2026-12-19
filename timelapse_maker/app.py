from __future__ import annotations

from collections import OrderedDict, deque
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from types import SimpleNamespace
import math
import threading
import weakref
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
from .playback import DECODE_LOCK, _chunk_bounds, prepare_playback, read_still
from .scrub_cache import (QUALITY, Recipe, ScrubManager, render_budget, _remove_abandoned, clear_proxies, decode_plan, proxy_coverage, proxy_names,
                          proxy_summary, proxy_usage, thumbnail_scale)
from .presets import (EXPORT_BUILTINS, apply_export_preset, export_values, import_legacy_presets,
                      list_export_presets, load_export_preset, preset_dir, remove_export_preset, restore_export_preset, save_export_preset)
from .crop_presets import (CROP_BUILTINS, apply_crop_preset, list_crop_presets, save_clip_crop_preset,
                           remove_crop_preset, restore_crop_preset)
from .project import Crop, PanZoom, Straighten, Transform, Warp, Project, SequenceRef, Timing
from .transform import geometry_matrix
from .transform_ui import TransformEditor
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
from . import spin_drag
from .sequence_facts import card_details
from .operations import ProjectFile, ProjectSession, import_folder, project_from_editor, scan_project, missing_source_paths
from .relink import capture_sources, review_relink, apply_relink
from .relink_ui import present_relink_review
from .rendering import planned_outputs, render_project, validate_project_sources
from .runner import BackgroundRunner, FFmpegRunner, StillRunner, close_still_worker, playback_runner
from .preferences import store as preference_store, read_preferences, runtime_values, update_preferences
from .preferences_ui import proxy_size, PreferencesWindow
from .ui_scale import InterfaceScale, fitting_scale
from . import palette
from .timing_ui import TrimEditor
from .timeline_ui import TimelineEditor
from .sequence_order_ui import OrderRow, SequenceOrderDrag
from .retime_ui import RetimeEditor
from .deflicker_ui import DeflickerEditor
from .ramp_ui import RampEditor
from .color_drift_ui import ColorDriftEditor
from .spots_ui import SpotsEditor
from .stabilize_ui import StabilizeEditor
from .denoise_ui import DenoiseEditor
from .export_ui import Choice, ChoiceButtons, PlannedFiles, FORMATS, CODEC_NAMES, PROFILES, codec_choices
from .deflicker import ExposureSession, with_exposure
from .engine import validate_cleanup, validate_deflicker
CLEANUP_TIME_TOOLS = ('ramp', 'color_drift', 'denoise')
CLEANUP_FIELDS = tuple(name for name in Timing.__dataclass_fields__ if name.startswith(("ramp_", "color_drift_", "spots", "stabilize_", "denoise_")))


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
        super().__init__(application=app, title=APP_NAME, default_width=WINDOW_WIDTH, default_height=WINDOW_HEIGHT)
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
        self._trim_cuts, self._trim_splits = (), ()
        self._timeline_tool = 'select'   # timeline edit mode: select, trim or blade
        self._hold_saved_seconds = 1.0
        self._retime_nodes = ()
        self._pan_zoom = PanZoom()
        self._straighten = Straighten()
        self._transform = Transform()
        self._warp = Warp()
        self._lens = Lens()
        self._warp_preview = WarpPreview()
        self._warp_preview_before = WarpPreview()  # separate cache: the split view draws two pipelines per frame
        self._warp_preview_reference = WarpPreview()
        self._reference = None  # a saved Result frame (any clip) that Wipe can compare against
        self._cleanup = {}  # clean-up tool fields of the active clip (CLEANUP_FIELDS)
        self._still_spots = ()  # Spots healed in the window's still previews of the active clip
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
        self._proxy_play = False   # playing from proxy media (no separate playback cache)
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
        monitor = _monitor_size()
        self.set_default_size(*_open_size(_saved_window_size(self.settings_store), monitor))
        if _opens_maximized(_settings_get_bool(self.settings_store, "window-maximized", False), monitor):
            self.maximize()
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
        # Middle-drag on any number field; the whole drag is one undo step (history may be replaced on open).
        spin_drag.install(self, lambda: self.history.begin_group(), lambda: self.history.end_group())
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
        show_page = Gio.SimpleAction.new("show-page", GLib.VariantType.new("s"))
        show_page.connect("activate", lambda _action, page: self._page_buttons[page.get_string()].set_active(True)
                          if page.get_string() in getattr(self, "_page_buttons", {}) else None)
        self.add_action(show_page)
        app = self.get_application()
        if app is not None:
            for action, accels in (("win.new-project", ["<Primary>n"]), ("win.open-project", ["<Primary>o"]),
                                   ("win.save-project", ["<Primary>s"]), ("win.save-as", ["<Primary><Shift>s"]),
                                   ("win.undo", ["<Primary>z"]), ("win.redo", ["<Primary><Shift>z", "<Primary>y"]),
                                   ("win.preferences", ["<Primary>comma"]), ("win.shortcuts", ["<Primary>question"]),
                                   ("win.show-page::Media", ["<Alt>1"]), ("win.show-page::Edit", ["<Alt>2"]),
                                   ("win.show-page::Deliver", ["<Alt>3"])):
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
        editing = hasattr(self, 'tool_rail') and self.workspace.get_visible_child_name() in ('Framing', 'Timing')
        if editing and not self._typing() and state & Gdk.ModifierType.CONTROL_MASK and Gdk.keyval_to_lower(key) == Gdk.KEY_b:
            self._split_at_playhead(); return True
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK) or self._typing():
            return False
        if (key in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self._cleanup_viewer_tool() == 'spots'
                and getattr(self, '_spot_selected', None) is not None):
            self._cleanup_remove_spot(self._spot_selected); return True
        if editing and key in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.timeline_editor.delete_selected(
                shift=bool(state & Gdk.ModifierType.SHIFT_MASK)):
            return True
        if key == Gdk.KEY_backslash:
            self._set_compare_hold(True); return True
        if key == Gdk.KEY_space and self.play_button.get_mapped() and self.play_button.get_sensitive():
            self.play_button.set_active(not self.play_button.get_active()); return True
        if key == Gdk.KEY_Home and self.play_button.get_mapped():
            self._preview_to_start(); return True
        if key in (Gdk.KEY_Left, Gdk.KEY_Right) and self.play_button.get_mapped() and self.play_button.get_sensitive():
            self._step_preview(-1 if key == Gdk.KEY_Left else 1); return True
        if editing and key in (Gdk.KEY_Up, Gdk.KEY_Down) and state & Gdk.ModifierType.SHIFT_MASK and self.play_button.get_mapped():
            self.timeline_editor.to_marker(-1 if key == Gdk.KEY_Up else 1); return True
        if editing and key in (Gdk.KEY_m, Gdk.KEY_M):
            self._toggle_marker(); return True
        if editing and key in (Gdk.KEY_n, Gdk.KEY_N):
            snap = self.timeline_editor.snap_button; snap.set_active(not snap.get_active())
            self._toast(f"Snapping {'on' if snap.get_active() else 'off'}."); return True
        if editing and key in (Gdk.KEY_Up, Gdk.KEY_Down) and self.play_button.get_mapped():
            (self.timeline_editor.to_section_start if key == Gdk.KEY_Up else self.timeline_editor.to_section_end)()
            return True
        if hasattr(self, 'tool_rail') and self.workspace.get_visible_child_name() in ('Framing', 'Timing'):
            from .inspector_ui import TOOLS
            letter = Gdk.keyval_name(Gdk.keyval_to_lower(key)) or ''
            if letter in ('a', 'b'):  # timeline edit modes, as in Resolve: A Select, B Blade (T is Trim, below)
                self._set_timeline_tool('select' if letter == 'a' else 'blade'); return True
            tool = next((tool for tool, *_rest, shortcut in TOOLS if shortcut.lower() == letter), None)
            if tool: self._rail_tool(tool); return True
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
        return hasattr(self, "split_button") and self.tabs["Framing"].get_active() and (
            self.split_button.get_active() or self._reference_active())

    def _split_drag_begin(self, gesture, x, _y) -> None:
        box = getattr(self, "_split_box", None)
        if self._reference_active() and self.reference_overlay.get_active():
            gesture.set_state(Gtk.EventSequenceState.DENIED); return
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
        reference = self._reference if self._reference_active() else None
        if reference and self.reference_overlay.get_active():
            return self._paint_overlay(snapshot, area, reference, x, y, w, h)
        split_x = x + w * self._split
        snapshot.push_clip(Graphene.Rect().init(x, y, max(0.0, split_x - x), h))
        backdrop = Gdk.RGBA(); backdrop.parse('#0b0c0d')
        snapshot.append_color(backdrop, Graphene.Rect().init(x, y, w, h))
        try:  # the clip must always be popped, or the whole frame's snapshot is corrupted
            if reference:
                self._append_frame(snapshot, area, self._warp_preview_reference, reference.texture, reference.settings,
                                   reference.size, reference.matrix, reference.pan_rect, x, y, w, h)
            else:
                before = stage_settings(settings, tool, output=False)
                self._append_frame(snapshot, area, self._warp_preview_before, self._preview_texture, before,
                                   self._preview_size, None, self._output_rect() if before.pan_zoom_enabled else None,
                                   x, y, w, h)
        except (ValueError, RuntimeError, ZeroDivisionError):
            pass  # an invalid earlier stage leaves the left side empty; its own tool reports the problem
        finally:
            snapshot.pop()
        ctx = snapshot.append_cairo(Graphene.Rect().init(x - 12, y, w + 24, h))
        ctx.set_source_rgb(*palette.INK); ctx.set_line_width(2)
        ctx.move_to(split_x, y); ctx.line_to(split_x, y + h); ctx.stroke()
        ctx.arc(split_x, y + h / 2, 7, 0, 6.2832); ctx.fill()
        ctx.select_font_face("Sans"); ctx.set_font_size(12)
        first = f"Reference · {reference.label}" if reference else "Before"
        for text, tx in ((first, x + 8), ("After", x + w - 8)):
            extents = ctx.text_extents(text)
            left = tx if text == first else tx - extents.width
            ctx.set_source_rgba(0, 0, 0, 0.55); ctx.rectangle(left - 4, y + 6, extents.width + 8, extents.height + 8); ctx.fill()
            ctx.set_source_rgb(*palette.INK); ctx.move_to(left, y + 10 + extents.height); ctx.show_text(text)

    def _paint_overlay(self, snapshot, area, reference, x, y, w, h) -> None:
        """The reference over the whole Result at the chosen opacity (no divider)."""
        opacity = self.reference_opacity.get_value() / 100
        snapshot.push_clip(Graphene.Rect().init(x, y, w, h))
        snapshot.push_opacity(opacity)
        try:
            self._append_frame(snapshot, area, self._warp_preview_reference, reference.texture, reference.settings,
                               reference.size, reference.matrix, reference.pan_rect, x, y, w, h)
        except (ValueError, RuntimeError, ZeroDivisionError):
            pass
        finally:
            snapshot.pop(); snapshot.pop()
        ctx = snapshot.append_cairo(Graphene.Rect().init(x, y, w, h))
        ctx.select_font_face("Sans"); ctx.set_font_size(12)
        text = f"Reference · {reference.label} · {round(opacity * 100)}%"
        extents = ctx.text_extents(text)
        ctx.set_source_rgba(0, 0, 0, 0.55); ctx.rectangle(x + 4, y + 6, extents.width + 8, extents.height + 8); ctx.fill()
        ctx.set_source_rgb(*palette.INK); ctx.move_to(x + 8, y + 10 + extents.height); ctx.show_text(text)

    def _append_frame(self, snapshot, area, cache, texture, settings, size, matrix, pan_rect, x, y, w, h) -> None:
        """Draw ``texture`` through ``settings``' framing, fitted into the box (x, y, w, h)."""
        ox, oy, rw, rh = framing_domain(settings, size)
        bx, by, scale = fit_image(w, h, rw, rh); bx += x; by += y
        if (settings.lens_profile is not None or settings.lens_manual_enabled or settings.straighten_enabled
                or settings.transform_enabled or settings.warp_enabled or settings.pan_zoom_enabled):
            if matrix is None: matrix = geometry_matrix(settings, size, self._playhead_piece()[0])
            cache.append(snapshot, area, texture, settings, size, matrix, scale, scale,
                         bx - ox * scale, by - oy * scale, pan_rect=pan_rect, coarse=self._playhead_moving())
        else:
            snapshot.append_texture(texture, Graphene.Rect().init(bx - ox * scale, by - oy * scale,
                                                                  size[0] * scale, size[1] * scale))

    def _current_texture(self):
        """The shown frame as a texture, rebuilt only when the frame changes."""
        pixbuf = self.preview_pixbuf
        if pixbuf is not None and self._texture_pixbuf is not pixbuf:
            pixel_format = Gdk.MemoryFormat.R8G8B8A8 if pixbuf.get_has_alpha() else Gdk.MemoryFormat.R8G8B8
            self._preview_texture = Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(),
                                                        pixel_format, pixbuf.read_pixel_bytes(), pixbuf.get_rowstride())
            self._texture_pixbuf = pixbuf
        return self._preview_texture if pixbuf is not None else None

    def _reference_active(self) -> bool:
        return self._reference is not None and getattr(self, '_view_mode', None) == 'reference'

    def _set_reference(self, *_args) -> bool:
        """Keep the frame the Result viewer shows now (its clip, photo and corrections) as the Wipe reference."""
        sequence, size, texture = self._preview_sequence(), self._preview_size, self._current_texture()
        if not self.tabs['Framing'].get_active() or sequence is None or size is None or texture is None:
            self._toast('Show a frame on the Edit page to use it as the reference.'); return False
        settings = stage_settings(self._settings(), self.framing_tool.get_active_id(), output=True)
        try:
            framing_domain(settings, size)
            matrix = geometry_matrix(settings, size, self._playhead_piece()[0])
        except ValueError as error:
            self._toast(str(error)); return False
        pan_rect = self._output_rect() if settings.pan_zoom_enabled else None
        photo = Path(self._preview_path).stem if self._preview_path else '?'
        self._reference = SimpleNamespace(texture=texture, settings=settings, size=size, matrix=matrix,
                                          pan_rect=pan_rect, label=photo if photo == sequence.frames[0].stem
                                          else f'{photo} ({sequence.frames[0].stem})')
        self._warp_preview_reference.clear()
        self._toast(f'Reference: {self._reference.label}. Go to the frame to match; your edits apply as usual.')
        return True

    def _draw_guides(self, ctx, x, y, w, h) -> None:
        if w <= 0 or h <= 0: return
        ctx.set_line_width(1)
        if self._guides.get("thirds"):
            ctx.set_source_rgba(*palette.rgba(palette.GUIDE, 0.5))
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
            ctx.set_source_rgb(*palette.GUIDE); ctx.rectangle(round(gx) + .5, round(gy) + .5, gw - 1, gh - 1); ctx.stroke()
        if self._guides.get("safe"):
            ctx.set_source_rgba(*palette.rgba(palette.GUIDE, 0.7)); ctx.set_dash([4, 4])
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
        header = Adw.HeaderBar(css_classes=["workspace-header", "app-header"])
        self.window_title = Adw.WindowTitle(title="Untitled project", subtitle="", css_classes=["project-title"])
        brand = Gtk.Box(spacing=8, css_classes=["app-brand"], valign=Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name(APP_ID)
        mark = Path(__file__).with_name("timelapse-maker-mark.svg")
        if not mark.is_file():
            mark = Path(__file__).resolve().parent.parent / "data/branding/timelapse-maker-mark.svg"
        if mark.is_file():
            icon.set_from_file(str(mark))
        icon.set_pixel_size(22)
        brand.append(icon)
        brand.append(Gtk.Label(label=APP_NAME))
        header.pack_start(brand)
        for icon_name, action, tip in (("edit-undo-symbolic", "win.undo", "Undo (Ctrl+Z)"),
                                       ("edit-redo-symbolic", "win.redo", "Redo (Ctrl+Shift+Z)")):
            header.pack_start(Gtk.Button(icon_name=icon_name, action_name=action, tooltip_text=tip,
                                         valign=Gtk.Align.CENTER, css_classes=["flat"]))
        display = self.get_display()
        Gtk.IconTheme.get_for_display(display).add_search_path(str(Path(__file__).with_name("icons") / "symbolic"))
        self.interface_scale = InterfaceScale(display, Path(__file__).with_name("workspace.css"))
        self._fit_scale = 1.0
        self.interface_scale.apply(self._effective_scale(_preference_value(self.settings_store, "interface-scale", 1.0)))
        self.connect("map", lambda *_: self._fit_interface_to_monitor())
        # Wayland may only know the output after the surface enters it, and the window can move monitors.
        self.connect("realize", lambda *_: self.get_surface().connect(
            "enter-monitor", lambda _surface, monitor: self._fit_interface_to_monitor(monitor)))
        # Pages: Media (Import + Sequences), Edit (Framing + Timing), Deliver (Export).
        # The five internal tabs still drive _show_page; the page bar and context strip select them.
        self.tabs = {}
        self.page_context = Gtk.CenterBox(css_classes=["page-context"])
        context_tabs = Gtk.Box(spacing=1, css_classes=["linked", "context-tabs"])
        self.page_context.set_center_widget(context_tabs)
        for name in ("Import", "Sequences", "Framing", "Timing", "Export"):
            tab = Gtk.ToggleButton(label=name, css_classes=["context-tab"])
            if self.tabs:
                tab.set_group(self.tabs["Import"])
            tab.connect("toggled", lambda button, page=name: self._show_page(page) if button.get_active() else None)
            self.tabs[name] = tab
            context_tabs.append(tab)
        self.tabs["Export"].set_visible(False)
        # Leaving the folder/sequence choice starts proxy building (it is parked while choosing).
        self.tabs["Import"].connect("toggled", lambda button: None if button.get_active() else GLib.idle_add(self._resume_proxies))
        header.set_title_widget(self.window_title)
        header.set_centering_policy(Adw.CenteringPolicy.STRICT)
        self._page_buttons = {}
        self._syncing_pages = False
        self._last_tab = {"Media": "Import", "Edit": "Framing", "Deliver": "Export"}
        pages = Gtk.Box(spacing=4)
        for page, icon_name, family in (("Media", "tm-media-symbolic", "fam-media"),
                                        ("Edit", "tm-edit-symbolic", "fam-edit"),
                                        ("Deliver", "tm-deliver-symbolic", "fam-deliver")):
            content = Gtk.Box(spacing=7)
            content.append(Gtk.Image(icon_name=icon_name, pixel_size=18))
            content.append(Gtk.Label(label=page))
            button = Gtk.ToggleButton(child=content, css_classes=["page-button", family],
                                      tooltip_text=f"{page} (Alt+{len(self._page_buttons) + 1})")
            if self._page_buttons:
                button.set_group(self._page_buttons["Media"])
            button.connect("toggled", self._page_button_toggled, page)
            self._page_buttons[page] = button
            pages.append(button)
        self.page_bar = Gtk.CenterBox(css_classes=["page-bar"])
        self.page_bar.set_center_widget(pages)
        originals = Gtk.Box(spacing=6, css_classes=["status-strip"], valign=Gtk.Align.CENTER)
        originals.append(Gtk.Image(icon_name="changes-prevent-symbolic", pixel_size=14))
        originals.append(Gtk.Label(label="Originals unchanged"))
        # Shown only while previews are being cached (editing programs' background caching indicator).
        self.cache_status = Gtk.Box(spacing=8, visible=False, valign=Gtk.Align.CENTER, css_classes=["cache-status"],
                                    tooltip_text="Preparing frames for smooth scrubbing; you can keep working")
        self.cache_label = Gtk.Label(css_classes=["dim-label", "numeric"])
        self.cache_bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER, width_request=90)
        self.cache_status.append(self.cache_label); self.cache_status.append(self.cache_bar)
        self.proxy_build_all = Gtk.Button(label="Build all", visible=False, valign=Gtk.Align.CENTER,
                                          css_classes=["flat", "compact-button"],
                                          tooltip_text="Build the proxies of every sequence in the export now, one at a time")
        self.proxy_build_all.connect("clicked", lambda *_: self._build_all_proxies())
        self.cache_status.append(self.proxy_build_all)
        originals.append(self.cache_status)
        self.page_bar.set_start_widget(originals)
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
                                        valign=Gtk.Align.CENTER, css_classes=["flat"])
        header.pack_end(project_button)
        self._toolbar_buttons.append((project_button, project_icon, "Project"))
        toolbar.add_top_bar(header)
        toolbar.add_top_bar(self.page_context)
        toolbar.add_bottom_bar(self.page_bar)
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
            single_click_activate=False, css_classes=['sequence-order'])  # hover only highlights; a click loads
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
        self.framing_empty.append(Gtk.Label(label="Choose your output mode and sequence order in Media,\nthen click Open in Edit.", wrap=True, justify=Gtk.Justification.CENTER))
        back = Gtk.Button(label="Go to Media", halign=Gtk.Align.CENTER)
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
        edit = Gtk.Button(label="Open in Edit", css_classes=["suggested-action"])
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
            button.connect("clicked", lambda *_: (setattr(self, "_cleanup_tool", None), self._sync_edit_tool()))  # a direct choice leaves the clean-up tool
        self.timing_header.set_center_widget(self.timing_tools)
        self.timing_info = Gtk.Label(css_classes=["dim-label", "monospace"])
        self.timing_header.set_end_widget(self.timing_info)
        timing.append(self.timing_header)
        self.timing_content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, vexpand=True)
        # Placed into the Edit stage by _show_page.
        self.timing_scroll = Gtk.ScrolledWindow(child=self.timing_content, vexpand=True,
            hscrollbar_policy=Gtk.PolicyType.NEVER, min_content_height=220)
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
        # Editor-ready check of the planned outputs; scrolls so the page still fits the minimum window height.
        self.delivery_review.append(Gtk.ScrolledWindow(child=self.planned_files.check, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                                       max_content_height=240, propagate_natural_height=True))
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

        crop_actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, css_classes=["inspector-form"])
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
        self.crop_presets.set_hexpand(True)
        crop_actions.append(self.crop_presets)
        self.crop_lock = Gtk.CheckButton(label="Lock ratio", tooltip_text="Keep the crop's aspect ratio while resizing")
        self.crop_lock.connect('toggled', lambda *_: self._crop_lock_toggled())
        crop_actions.append(self.crop_lock)
        self.draw_crop_button = Gtk.Button(label="Draw crop")
        self.draw_crop_button.connect('clicked', lambda *_: self._begin_draw_crop())
        self.save_crop_button = Gtk.Button(label="Save preset…")
        self.save_crop_button.connect('clicked', lambda *_: self._edit_crop_preset())
        crop_buttons = Gtk.Box(spacing=6, homogeneous=True)
        crop_buttons.append(self.draw_crop_button); crop_buttons.append(self.save_crop_button)
        crop_actions.append(crop_buttons)
        self.framing_tool = ChoiceButtons({'lens': 'Lens Correction', 'crop': 'Crop', 'straighten': 'Straighten', 'transform': 'Transform', 'pan_zoom': 'Pan & Zoom', 'warp': 'Warp', 'spots': 'Spots', 'stabilize': 'Stabilize'})
        self.framing_tool.set_hexpand(False)
        self.framing_tool.set_halign(Gtk.Align.CENTER)
        self.framing_tool.set_active_id('crop')
        framing.append(crop_actions)
        self.crop_preset_editor = Gtk.Box(spacing=6, visible=False)
        self.crop_preset_name = _entry("Preset name")
        self.crop_preset_name.set_max_length(64)
        self.crop_preset_name.connect('activate', lambda *_: self._save_crop_preset())
        self.crop_preset_name.connect('changed', lambda *_: self._sync_crop_preset())
        self.crop_preset_name.set_tooltip_text("Preset name")
        self.crop_preset_name.set_hexpand(True)
        self.crop_preset_name.update_property([Gtk.AccessibleProperty.LABEL], ["Preset name"])
        self.crop_preset_editor.append(self.crop_preset_name)
        self.save_crop_named = Gtk.Button(label="Save")
        self.save_crop_named.connect('clicked', lambda *_: self._save_crop_preset())
        self.crop_preset_editor.append(self.save_crop_named)
        cancel = Gtk.Button(label="Cancel")
        cancel.connect('clicked', lambda *_: self.crop_preset_editor.set_visible(False))
        self.crop_preset_editor.append(cancel)
        framing.append(self.crop_preset_editor)
        self.undo_crop_removal = Gtk.Button(label="Undo preset removal", halign=Gtk.Align.START, visible=False)
        self.undo_crop_removal.connect('clicked', lambda *_: self._undo_crop_preset_removal())
        framing.append(self.undo_crop_removal)
        for parent, fields in (
            (framing, (("Left", self.crop_x), ("Top", self.crop_y), ("Width", self.crop_width), ("Height", self.crop_height))),
        ):
            grid = Gtk.Grid(row_spacing=6, column_spacing=8, column_homogeneous=False)
            for row, (label, widget) in enumerate(fields):
                caption = Gtk.Label(label=label, xalign=0, mnemonic_widget=widget, css_classes=["form-label"])
                if parent is framing:
                    # Two label/field pairs per row: Left/Top, then Width/Height.
                    widget.set_size_request(72, -1)
                    widget.set_hexpand(True)
                    if isinstance(widget, Gtk.SpinButton):
                        widget.set_width_chars(5)
                    if isinstance(widget, Gtk.Entry):
                        widget.set_width_chars(6)
                        widget.set_max_width_chars(6)
                    grid.attach(caption, (row % 2) * 2, row // 2, 1, 1)
                    grid.attach(widget, (row % 2) * 2 + 1, row // 2, 1, 1)
                else:
                    grid.attach(caption, 0, row, 1, 1)
                    grid.attach(widget, 1, row, 1, 1)
            parent.append(grid)
        framing.append(Gtk.Label(label="Drag inside the box to move it, or drag an edge or corner to resize.",
                                 wrap=True, xalign=0, max_width_chars=40, css_classes=["dim-label"]))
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
        self.render_button = Gtk.Button(label="Export selected", css_classes=["render-action"])
        self.render_button.connect("clicked", lambda *_: self._render_selected())
        progress_heading.append(self.render_button)
        self.export_cancel = Gtk.Button(label="Cancel export", sensitive=False)
        self.export_cancel.connect("clicked", lambda *_: self._cancel())
        progress_heading.append(self.export_cancel)
        export.append(progress_heading)
        self.monitor_label = Gtk.Label(xalign=1, ellipsize=3, visible=False, css_classes=["dim-label", "numeric", "status-strip"])
        self.page_bar.set_end_widget(self.monitor_label)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, vexpand=True)
        self.viewer = right
        self.preview_area = _PreviewArea(self._snapshot_preview, hexpand=True, vexpand=True, css_classes=["viewport"])
        self.preview_area.set_size_request(220, 140)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._crop_begin)
        drag.connect("drag-update", self._crop_update)
        drag.connect("drag-end", self._crop_end)
        self.preview_area.add_controller(drag)
        remove_spot = Gtk.GestureClick(button=3)
        remove_spot.connect("pressed", self._cleanup_right_click)
        self.preview_area.add_controller(remove_spot)
        spot_scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        spot_scroll.connect("scroll", self._cleanup_scroll)
        self.preview_area.add_controller(spot_scroll)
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
        # Sections: the pieces between cuts (Resolve: Up/Down go to the previous/next edit).
        section_start = Gtk.Button(icon_name="tm-section-start-symbolic",
                                   tooltip_text="Start of this section (Up); again for the previous section")
        section_start.connect("clicked", lambda *_: self.timeline_editor.to_section_start())
        section_end = Gtk.Button(icon_name="tm-section-end-symbolic",
                                 tooltip_text="End of this section (Down); again for the next section")
        section_end.connect("clicked", lambda *_: self.timeline_editor.to_section_end())
        self.section_buttons = (section_start, section_end)
        for widget in (timeline_start, start_button, section_start, previous, self.play_button, next_button, section_end):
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
        # Says when Output is not the finished look yet (effects rendering, or a stage shown only on export).
        self.output_render_note = Gtk.Label(visible=False, xalign=0, css_classes=["render-note"])
        self.output_header.append(self.output_render_note)
        self.output_dimensions = Gtk.Label(xalign=0, css_classes=["dim-label", "monospace"])
        self.output_frame_info = Gtk.Label(xalign=1, hexpand=True, ellipsize=3, css_classes=["dim-label", "monospace"])
        self.output_header.append(self.output_dimensions); self.output_header.append(self.output_frame_info)
        # Reference mode: Wipe (divider) or Overlay at an opacity.
        self.reference_controls = Gtk.Box(spacing=6, visible=False, css_classes=["reference-controls"])
        self.reference_overlay = Gtk.ToggleButton(label="Overlay", css_classes=["flat", "compact-button", "reference-overlay"],
                                                  tooltip_text="Show the reference over the Result instead of a wipe")
        self.reference_opacity = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 5)
        self.reference_opacity.set_value(50); self.reference_opacity.set_size_request(110, -1)
        self.reference_opacity.set_draw_value(False); self.reference_opacity.set_sensitive(False)
        self.reference_opacity.set_tooltip_text("Reference opacity")
        self.reference_opacity.update_property([Gtk.AccessibleProperty.LABEL], ["Reference opacity"])
        self.reference_opacity.connect("value-changed", lambda *_: self.output_area.queue_draw())
        def overlay_toggled(button):
            self.reference_opacity.set_sensitive(button.get_active()); self.output_area.queue_draw()
        self.reference_overlay.connect("toggled", overlay_toggled)
        self.reference_controls.append(self.reference_overlay); self.reference_controls.append(self.reference_opacity)
        self.output_header.append(self.reference_controls)
        self.compare_button = Gtk.ToggleButton(label="Before", css_classes=["flat", "compact-button", "compare-before"],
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
        # compare_button and guides_button go to the Edit viewer bar; the Wipe mode drives split_button.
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
        right.append(framing)
        self.pan_zoom_editor = PanZoomEditor(self)
        right.append(self.pan_zoom_editor)
        self.straighten_editor = StraightenEditor(self)
        right.append(self.straighten_editor)
        self.transform_editor = TransformEditor(self)
        right.append(self.transform_editor)
        self.warp_editor = WarpEditor(self)
        right.append(self.warp_editor)
        self.lens_editor = LensEditor(self)
        right.append(self.lens_editor)
        for editor in (self.crop_panel, self.pan_zoom_editor, self.straighten_editor, self.transform_editor, self.warp_editor, self.lens_editor):
            editor.set_halign(Gtk.Align.FILL)
            editor.add_css_class('framing-settings')
        warp_drag = Gtk.GestureDrag(button=1)
        warp_drag.connect("drag-begin", lambda g,x,y: self._transform_drag(g, x, y, 'begin') or self.warp_editor.begin(x,y))
        warp_drag.connect("drag-update", lambda g,x,y: self._transform_drag(g, x, y, 'update') or self.warp_editor.move(x,y))
        warp_drag.connect("drag-end", lambda g,x,y: self._transform_drag(g, x, y, 'end') or self.warp_editor.end(x,y))
        self.output_area.add_controller(warp_drag)
        transform_scroll = Gtk.EventControllerScroll(flags=Gtk.EventControllerScrollFlags.VERTICAL)
        transform_scroll.connect("scroll", self._transform_scroll)
        self.output_area.add_controller(transform_scroll)
        split_drag = Gtk.GestureDrag(button=1, propagation_phase=Gtk.PropagationPhase.CAPTURE)
        split_drag.connect("drag-begin", self._split_drag_begin)
        split_drag.connect("drag-update", self._split_drag_update)
        split_drag.connect("drag-end", lambda *_: setattr(self, "_split_drag_x", None))
        self.output_area.add_controller(split_drag)
        self.framing_tool.connect('changed', lambda *_: self._show_framing_tool())
        self.filmstrip = Gtk.DrawingArea(height_request=42, hexpand=True)
        self.filmstrip.set_draw_func(self._draw_filmstrip)
        def scrub_to(x):
            self.preview_slider.set_value(
                round(max(0, min(1, x / max(1, self.filmstrip.get_width()))) * max(0, self._preview_count() - 1)))
        scrub = Gtk.GestureDrag()  # click to jump, drag to scrub
        scrub.connect("drag-begin", lambda _g, x, _y: scrub_to(x))
        scrub.connect("drag-update", lambda g, dx, _dy: scrub_to(g.get_start_point()[1] + dx))
        self.filmstrip.add_controller(scrub)
        self.filmstrip.set_tooltip_text("Click or drag to scrub")
        right.append(self.filmstrip)
        right.append(self.preview_slider)
        self.preview_controls = controls_row
        right.append(controls_row)
        self.retime_editor = RetimeEditor(self)
        self.viewer.append(self.retime_editor.sequence_controls)
        self.trim_editor = TrimEditor(self)
        self.timing_content.append(self.trim_editor)
        self.deflicker_editor = DeflickerEditor(self)
        self.timing_content.append(self.deflicker_editor)
        # Clean-up tools (docs/CLEANUP_TOOLS.md): pure Inspector bodies that send RenderSettings patches.
        self.cleanup_editors = {'ramp': RampEditor(self._change_cleanup, self), 'color_drift': ColorDriftEditor(self._change_cleanup, self),
                                'spots': SpotsEditor(self._change_cleanup), 'stabilize': StabilizeEditor(self._change_cleanup),
                                'denoise': DenoiseEditor(self._change_cleanup)}
        self.ramp_editor, self.spots_editor = self.cleanup_editors['ramp'], self.cleanup_editors['spots']
        self.stabilize_editor = self.cleanup_editors['stabilize']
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
        self._build_edit_body()
        self.details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=4)
        self.details.append(Gtk.Separator())
        self.details.append(Gtk.Label(label="File details", xalign=0, css_classes=["section-title"]))
        self.details_grid = Gtk.Grid(column_spacing=12, row_spacing=6, hexpand=True)
        self.detail_values = []
        for index, label in enumerate(("File type", "File size", "Dimensions")):
            # Label/value rows: the Frame inspector is a narrow column.
            self.details_grid.attach(Gtk.Label(label=label, xalign=0, css_classes=["dim-label"]), 0, index, 1, 1)
            value = Gtk.Label(xalign=0, hexpand=True, wrap=True)
            self.details_grid.attach(value, 1, index, 1, 1)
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
        self._build_media_layout()
        self._build_deliver_layout(export)
        self.workspace.connect("notify::visible-child-name", lambda *_: self._sync_page_bar())
        self.tabs["Import"].set_active(True)
        self._sync_page_bar()

    _PAGE_OF_TAB = {"Import": "Media", "Sequences": "Media", "Framing": "Edit", "Framing setup": "Edit",
                    "Timing": "Edit", "Export": "Deliver"}

    def _page_button_toggled(self, button, page: str) -> None:
        if self._syncing_pages or not button.get_active():
            return
        tab = self._last_tab[page]
        if page == "Media" and not self._import_confirmed:
            tab = "Import"
        if self.tabs[tab].get_active():
            self._show_page(tab)
        else:
            self.tabs[tab].set_active(True)
        self._sync_page_bar()  # _show_page may refuse; reflect the page actually shown

    def _sync_page_bar(self) -> None:
        if not hasattr(self, "_page_buttons"):
            return
        visible = self.workspace.get_visible_child_name() or "Import"
        page = self._PAGE_OF_TAB.get(visible, "Media")
        if visible in self.tabs:
            self._last_tab[page] = visible
        self._syncing_pages = True
        try:
            self._page_buttons[page].set_active(True)
        finally:
            self._syncing_pages = False
        for name, tab in self.tabs.items():
            tab.set_visible(self._PAGE_OF_TAB[name] == page == "Media")
        # Media steps through Review / Change selection, Edit uses the tool rail, Deliver has no sub-pages.
        self.page_context.set_visible(False)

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
            if name in ("Framing", "Timing") and self.edit_split.get_parent() is not target:
                if self.edit_split.get_parent(): self.edit_split.get_parent().remove(self.edit_split)
                target.insert_child_after(self.edit_split, target.get_first_child())
        if name in ("Sequences", "Framing", "Timing"):
            parent = self.viewer.get_parent()
            if parent:
                parent.remove(self.viewer)
            if name == "Sequences":
                self.sequence_view.insert_child_after(self.viewer, self.sequence_range)
            elif name == "Framing":
                self.stage.append(self.viewer)
            else:
                self.retime_workspace.prepend(self.viewer)
        if name == "Timing" and self.timing_scroll.get_parent() is not self.stage:
            self.stage.append(self.timing_scroll)
        elif name == "Framing" and self.timing_scroll.get_parent() is self.stage:
            self.stage.remove(self.timing_scroll)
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
        for button in getattr(self, 'section_buttons', ()): button.set_visible(name != 'Sequences')
        self.framing_tool.set_visible(name == 'Framing')
        # Editor bodies live in Inspector rows, which open and close themselves; the active tool decides on-image editing.
        for editor in (self.crop_panel, self.pan_zoom_editor, self.straighten_editor, self.transform_editor, self.warp_editor, self.lens_editor):
            editor.set_visible(name in ('Framing', 'Timing'))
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
        if hasattr(self, "deliver_timeline_slot"):
            editor, home = self.timeline_editor, self.edit_split
            target = self.deliver_timeline_slot if name == "Export" else home if name in ("Framing", "Timing") else None
            if target is not None and editor.get_parent() is not target:
                if editor.get_parent() is home: home.set_end_child(None)
                elif editor.get_parent(): editor.get_parent().remove(editor)
                home.set_end_child(editor) if target is home else target.append(editor)
                editor.sync()
        if name == "Export": self._refresh_delivery()
        if name == "Sequences": self._refresh_sequence_order()
        if name in ("Import", "Sequences") and hasattr(self, "folder_tree"):
            self._place_media_tree(name); self._queue_folder_tree()
        self._refresh_control_sensitivity()
        self._sync_edit_tool()

    @staticmethod
    def _move_children(source, target) -> None:
        child = source.get_first_child()
        while child is not None:
            following = child.get_next_sibling()
            source.remove(child); target.append(child)
            child = following

    @staticmethod
    def _paned(start, end, size, orientation=Gtk.Orientation.HORIZONTAL, *, end_fixed=True):
        """A resizable split opening with `size` px for the fixed side (end by default)."""
        paned = Gtk.Paned(orientation=orientation, start_child=start, end_child=end,
                          resize_start_child=end_fixed, resize_end_child=not end_fixed,
                          shrink_start_child=False, shrink_end_child=False, hexpand=True, vexpand=True)
        if end_fixed:
            paned.connect('notify::max-position', MainWindow._place_edit_split, size)
        else:
            paned.set_position(size)
        return paned

    @staticmethod
    def _panel(title, child, *extra):
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["media-panel"],
                        accessible_role=Gtk.AccessibleRole.GROUP)
        panel.update_property([Gtk.AccessibleProperty.LABEL], [title])
        head = Gtk.Box(spacing=8, css_classes=["panel-header"])
        head.append(Gtk.Label(label=title, xalign=0, hexpand=True, css_classes=["heading"]))
        for widget in extra: head.append(widget)
        panel.append(head); panel.append(child)
        return panel

    def _build_media_layout(self) -> None:
        """Media: folder tree | stage | frame inspector, with the sequence list beneath (prototype #media)."""
        from .folder_tree_ui import FolderTree
        from .ui_scale import current_scale
        scale = current_scale()
        self.folder_tree = FolderTree(self._open_tree_folder, lambda: self._choose_folder(self.input_entry))
        self.folder_tree.add_css_class("folder-tree")
        self.folder_tree.set_size_request(round(240 * scale), -1); self.folder_tree.set_hexpand(True)
        # Import: tree | folder card, sample frames and Review.
        import_main = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, hexpand=True, css_classes=["media-main"])
        self._move_children(self.import_page, import_main)
        self.import_tree_slot = Gtk.Box(css_classes=["tree-slot"])
        for page in (self.import_page, self.sequences_page):
            page.remove_css_class("workspace-page"); page.set_spacing(0)
        self.import_page.append(self._paned(self.import_tree_slot, import_main, round(272 * scale), end_fixed=False))
        # Sequences: tree | viewer | frame inspector, over the ordered sequence list and output mode.
        output_row = self.sequences_page.get_first_child()
        footer = self.sequences_page.get_last_child()
        # Output mode decides everything downstream: centre of the footer, larger, between summary and Open in Edit.
        output_label = output_row.get_first_child()
        output_row.remove(output_label); output_row.remove(self.sequence_mode)
        edit_button = footer.get_last_child()
        footer.remove(self.selection_summary); footer.remove(edit_button)
        mode = Gtk.Box(spacing=10, css_classes=["output-mode"], valign=Gtk.Align.CENTER)
        mode.append(self.sequence_mode)  # the buttons say what they are; no "Output" label
        centred = Gtk.CenterBox(css_classes=["workspace-footer"], start_widget=self.selection_summary,
                                center_widget=mode, end_widget=edit_button)
        self.sequences_page.remove(footer); self.sequences_page.append(centred)
        footer = centred
        sequence_list = self.sequence_body.get_first_child()
        for widget in (output_row, footer): self.sequences_page.remove(widget)
        self.sequence_body.remove(sequence_list); self.sequence_body.remove(self.sequence_view)
        self.sequences_page.remove(self.sequence_body)
        self.sequence_view.remove(self.details_scroll)
        self.sequence_view.add_css_class("media-main")
        self.details_scroll.set_vexpand(True); self.details_scroll.set_size_request(-1, -1)
        self.frame_inspector = self._panel("Frame inspector", self.details_scroll)
        self.frame_inspector.set_size_request(round(320 * scale), -1)
        self.sequences_tree_slot = Gtk.Box(css_classes=["tree-slot"])
        top = self._paned(self.sequences_tree_slot,
                          self._paned(self.sequence_view, self.frame_inspector, 352), round(272 * scale), end_fixed=False)
        sequence_list.set_size_request(-1, -1)
        for widget in (sequence_list, footer, self.details):
            widget.set_margin_start(12); widget.set_margin_end(12)
        sequence_list.set_margin_top(8)
        list_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["media-panel", "sequence-pool"])
        output_row.add_css_class("panel-header"); list_panel.append(output_row); list_panel.append(sequence_list)
        # Column titles aligned with the row layout in _setup_order_row.
        titles = Gtk.Box(spacing=12, css_classes=["sequence-columns"], margin_start=12 + 12, margin_end=12 + 12)
        titles.append(Gtk.Label(width_chars=2)); titles.append(Gtk.Box(width_request=96))
        titles.append(Gtk.Label(label="Sequence", xalign=0, hexpand=True))
        for key, chars in self._ORDER_COLUMNS:
            titles.append(Gtk.Label(label=self._ORDER_TITLES[key], xalign=0, width_chars=chars, max_width_chars=chars))
        titles.append(Gtk.Box(width_request=80))
        sequence_list.insert_child_after(titles, sequence_list.get_first_child())
        # Media is one page: the import selection is reached from here instead of a tab.
        change = Gtk.Button(label="Change selection…", tooltip_text="Choose which detected sequences to import")
        change.connect("clicked", lambda *_: self.tabs["Import"].set_active(True))
        output_row.append(change)
        self.sequences_page.append(self._paned(top, list_panel, 300, Gtk.Orientation.VERTICAL))
        self.sequences_page.append(footer)
        self._tree_roots = None
        self._tree_sync_queued = False
        self.input_entry.connect("changed", lambda *_: self._queue_folder_tree())

    def _queue_folder_tree(self) -> None:
        # A folder change sets the text several times (scan cancel/restart); rebuild once.
        if not self._tree_sync_queued:
            self._tree_sync_queued = True
            GLib.idle_add(self._sync_folder_tree)

    @staticmethod
    def _within(path: str, root: str) -> bool:
        return Path(path) == Path(root) or Path(root) in Path(path).parents

    def _sync_folder_tree(self) -> bool:
        self._tree_sync_queued = False
        if not hasattr(self, "folder_tree"): return False
        folder = self.input_entry.get_text().strip()
        pictures = GLib.get_user_special_dir(GLib.UserDirectory.DIRECTORY_PICTURES)
        roots = list(self._tree_roots or ([pictures] if pictures else []))
        # Keep the tree stable: add a root only for a folder outside every existing root.
        if folder and not any(self._within(folder, root) for root in roots):
            roots.append(str(Path(folder).parent))
        if roots != self._tree_roots:
            self._tree_roots = roots
            self.folder_tree.set_roots(roots)
        self.folder_tree.set_current(folder or None)
        self.folder_tree.set_status(self.folder_summary.get_text() if folder else "Choose a folder of photos.")
        return False

    def _open_tree_folder(self, path: str) -> None:
        if path == getattr(self, "_scanned_root", None): return  # already imported; the text may be unscanned
        self._drop_folder(None, Gio.File.new_for_path(path), 0, 0)

    def _place_media_tree(self, name: str) -> None:
        slot = self.import_tree_slot if name == "Import" else self.sequences_tree_slot
        if self.folder_tree.get_parent() is not slot:
            if self.folder_tree.get_parent(): self.folder_tree.get_parent().remove(self.folder_tree)
            slot.append(self.folder_tree)

    def _build_deliver_layout(self, export) -> None:
        """Deliver: render settings | output preview | render queue (prototype #deliver)."""
        from .ui_scale import current_scale
        scale = current_scale()
        export.remove_css_class("workspace-page"); export.set_spacing(0)
        heading = export.get_first_child()
        progress_heading = self.render_button.get_parent()
        for widget in list(self._children(export)):
            if widget is not heading: export.remove(widget)
        heading.add_css_class("panel-header")
        # Settings column: the existing settings, without the log.
        log_label = self.log_scroll.get_prev_sibling()
        for widget in (log_label, self.log_scroll): self.delivery_left.remove(widget)
        self.delivery_body.remove(self.delivery_left)
        review_scroll = self.delivery_review.get_parent().get_parent()
        self.delivery_body.remove(review_scroll)
        settings = self._panel("Render settings", self.delivery_left)
        self.delivery_left.add_css_class("media-main")
        settings.set_size_request(round(340 * scale), -1)
        # Output preview and the render queue come from the old review column.
        preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["media-main"])
        queue = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, css_classes=["media-main"])
        heading = self.delivery_review.get_first_child()  # "Framing preview": the panel header replaces it
        for widget in list(self._children(self.delivery_review)):
            self.delivery_review.remove(widget)
            if widget is heading or isinstance(widget, Gtk.Separator) or (
                    isinstance(widget, Gtk.Label) and widget.get_label() == "Planned files"):
                continue
            (preview if widget in (self.export_preview, self.export_preview_note) else queue).append(widget)
        self.export_preview.set_vexpand(True)
        self.planned_files.set_vexpand(True); self.planned_files.set_max_content_height(-1)
        self.free_space = Gtk.Label(xalign=0, css_classes=["dim-label", "numeric"])
        queue.append(self.free_space)
        for bar in (self.progress, self.current_progress): queue.append(bar)
        queue.append(Gtk.Label(label="Render log", xalign=0, css_classes=["dim-label"], mnemonic_widget=self.log))
        self.log_scroll.set_vexpand(False); self.log_scroll.set_size_request(-1, 110)
        queue.append(self.log_scroll)
        actions = Gtk.Box(spacing=8, halign=Gtk.Align.END, css_classes=["queue-actions"])
        for button in (self.export_cancel, self.render_button):
            progress_heading.remove(button); actions.append(button)
        queue.append(actions)
        queue_panel = self._panel("Render queue", queue)
        queue_panel.set_size_request(round(360 * scale), -1)
        # The shared timeline moves here while Deliver is shown (prototype #deliver .timeline, under the preview).
        from .timeline_ui import TIMELINE_HEIGHT
        self.deliver_timeline_slot = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        middle = self._paned(self._panel("Output preview", preview), self.deliver_timeline_slot, TIMELINE_HEIGHT,
                             Gtk.Orientation.VERTICAL)
        middle.add_css_class('edit-split')
        self.delivery_body = self._paned(settings, self._paned(middle, queue_panel, 380),
                                         round(360 * scale), end_fixed=False)
        export.append(self.delivery_body)

    @staticmethod
    def _children(widget):
        child = widget.get_first_child()
        while child is not None:
            following = child.get_next_sibling(); yield child; child = following

    def _build_edit_body(self) -> None:
        """Edit page: tool rail | viewer bar, stage and curve panel | Inspector. Framing and Timing share it."""
        from .inspector_ui import Inspector, ToolRail
        from .ui_scale import current_scale
        self.edit_body = Gtk.Box(css_classes=["edit-body"], vexpand=True)
        for page in (self.framing_page, self.timing_page):
            page.remove_css_class("workspace-page"); page.set_spacing(0)  # edge to edge, like the prototype
        self.tool_rail = ToolRail(self._rail_tool)
        self.edit_body.append(self.tool_rail)
        bar = Gtk.Box(spacing=6, css_classes=["viewer-bar"])
        self.viewer_bar = bar
        transfer = self.copy_framing_button.get_parent()  # hold it before the header lets go
        for header in (self.framing_header, self.timing_header):
            header.set_start_widget(None); header.set_center_widget(None); header.set_end_widget(None)
            header.set_visible(False)
        self.clip_picker.set_halign(Gtk.Align.START)
        bar.append(self.clip_picker)
        self.timing_info.set_valign(Gtk.Align.CENTER)
        bar.append(self.timing_info)
        bar.append(Gtk.Box(hexpand=True))
        self.view_modes = {}
        modes = Gtk.Box(css_classes=["linked", "view-modes"])
        for mode, label, tip in (('source', 'Source', 'Source only'),
                                 ('split', 'Side by side', 'Source and Result side by side'),
                                 ('wipe', 'Wipe', 'Wipe: before on the left, after on the right. Drag the divider.'),
                                 ('result', 'Result', 'Result only'),
                                 ('reference', 'Reference', 'Reference: keeps the frame shown now. Go to any clip or frame and compare '
                                  'it with the Result: drag the divider, or use Overlay.')):
            button = Gtk.ToggleButton(label=label, tooltip_text=tip, active=mode == 'split', css_classes=[f'mode-{mode}'])
            if self.view_modes: button.set_group(self.view_modes['source'])
            button.connect('toggled', lambda b, m=mode: self._set_view_mode(m) if b.get_active() else None)
            self.view_modes[mode] = button; modes.append(button)
        self._view_mode = 'split'
        self.split_button.connect('toggled', lambda b: self._sync_view_modes())
        bar.append(modes)
        self.view_mode_box = modes
        self.compare_button.remove_css_class('compact-button'); self.guides_button.remove_css_class('compact-button')
        bar.append(self.compare_button); bar.append(self.guides_button)
        transfer.set_margin_start(6)
        bar.append(transfer)
        self.framing_transfer = transfer
        self.stage = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True, css_classes=["edit-stage"])
        self.curve_panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["curve-panel"], visible=False)
        head = Gtk.Box(spacing=8, css_classes=["panel-header"])
        self.curve_title = Gtk.Label(xalign=0, css_classes=["heading"])
        self.curve_subtitle = Gtk.Label(xalign=0, hexpand=True, ellipsize=3, css_classes=["dim-label"])
        head.append(self.curve_title); head.append(self.curve_subtitle)
        self.curve_panel.append(head)
        self.curve_stack = Gtk.Stack(vexpand=True)
        for name, editor in (('retime', self.retime_editor), ('deflicker', self.deflicker_editor), ('ramp', self.ramp_editor),
                             ('color_drift', self.cleanup_editors['color_drift'])):
            graph = getattr(editor, 'graph_panel', editor.graph)   # node toolbar + graph, where the editor has one
            # RetimeEditor.remove is its Remove-node button, so call Gtk.Box.remove explicitly.
            Gtk.Box.remove(graph.get_parent(), graph)
            graph.set_vexpand(True)
            self.curve_stack.add_named(graph, name)
            # Built inside an insensitive editor, it kept that inherited state across the move: clear it.
            graph.set_sensitive(False); graph.set_sensitive(True)
        from .stabilize_graph import StabilizeGraph
        self.stabilize_graph = StabilizeGraph(self)
        self.curve_stack.add_named(self.stabilize_graph.panel, 'stabilize')
        self.curve_panel.append(self.curve_stack)
        # Transport sits under the viewers, spanning Source and Result (prototype .transport).
        stage_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, vexpand=True)
        from .trim_view import TrimView
        self.trim_view = TrimView(); self.trim_view.set_visible(False)   # Resolve's trim view: frames either side of the edit, live
        stage_overlay = Gtk.Overlay(child=self.stage, vexpand=True)
        stage_overlay.add_overlay(self.trim_view)
        stage_column.append(stage_overlay); stage_column.append(self.timeline_editor.transport_header)
        self.edit_vpaned = Gtk.Paned(orientation=Gtk.Orientation.VERTICAL, start_child=stage_column, end_child=self.curve_panel,
                                     resize_end_child=False, shrink_end_child=False, shrink_start_child=False, vexpand=True)
        center = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["edit-center"], hexpand=True)
        center.append(bar); center.append(self.edit_vpaned)
        self.inspector = Inspector(self._inspector_tool)
        self.inspector.on_reset = self._reset_tool
        scale = current_scale()
        self.inspector.set_size_request(round(320 * scale), -1)
        for tool, widget in (('lens', self.lens_editor), ('crop', self.crop_panel), ('straighten', self.straighten_editor),
                             ('transform', self.transform_editor),
                             ('pan_zoom', self.pan_zoom_editor), ('warp', self.warp_editor), ('retime', self.retime_editor)):
            self.inspector.set_body(tool, widget)
        controls = getattr(self.deflicker_editor, 'controls', None)
        if controls is not None:
            side = controls.get_parent()
            self.inspector.set_body('deflicker', controls)
            side.set_visible(False)  # graph and controls moved out; don't leave an empty column
        self.inspector.set_body('trim', self.trim_editor.controls)
        for tool, editor in self.cleanup_editors.items():
            self.inspector.set_body(tool, editor)
            self.inspector.bind_switch(tool, editor.enabled)
        self.inspector.set_active('crop')
        self.inspector.on_toggle = self._inspector_row_toggled
        for tool, check in (('crop', self.crop_enabled), ('straighten', self.straighten_editor.enabled),
                            ('transform', self.transform_editor.enabled),
                            ('pan_zoom', self.pan_zoom_editor.enabled), ('warp', self.warp_editor.enabled),
                            ('retime', self.retime_enabled), ('deflicker', self.deflicker_editor.enabled)):
            self.inspector.bind_switch(tool, check)
        # A switch flipped at a neutral setting changes no pixels, so no preview refresh follows: update the
        # summaries ("On · no change" / "Off") once the editor has committed.
        for row in self.inspector.rows.values():
            if row.switch is not None:
                row.switch.connect('notify::active', lambda *_: GLib.idle_add(lambda: self._refresh_edit_summaries() and False))
        self.edit_paned = Gtk.Paned(start_child=center, end_child=self.inspector, resize_end_child=False,
                                    shrink_end_child=False, shrink_start_child=False, hexpand=True)
        # Open with a 352 px Inspector and a 250 px curve panel; afterwards the user's drag wins.
        self.edit_paned.connect('notify::max-position', self._place_edit_split, 352)
        self.edit_vpaned.connect('notify::max-position', self._place_edit_split, 250)
        self.edit_body.append(self.edit_paned)
        # Full-width timeline under everything, 208 px at first and resizable (prototype .split-h.t).
        from .timeline_ui import TIMELINE_HEIGHT
        Gtk.Box.remove(self.timeline_editor.get_parent(), self.timeline_editor)
        self.edit_split = self._paned(self.edit_body, self.timeline_editor, TIMELINE_HEIGHT, Gtk.Orientation.VERTICAL)
        self.edit_split.add_css_class('edit-split')
        self._framing_tool_shown = self.framing_tool.get_active_id()  # tool keys: _window_key

    @staticmethod
    def _place_edit_split(paned, _pspec, size):
        from .ui_scale import current_scale
        if getattr(paned, '_placed', False): return
        horizontal = paned.get_orientation() == Gtk.Orientation.HORIZONTAL
        total = paned.get_width() if horizontal else paned.get_height()
        # max-position already excludes the end child's minimum, so measure from the full extent.
        position = total - round(size * current_scale()) - 1
        start_minimum = paned.get_start_child().measure(paned.get_orientation(), -1)[0]
        # Wait for the real window size; a transient small allocation would clamp the start side.
        if position < start_minimum or position > paned.props.max_position: return
        paned._placed = True
        paned.set_position(position)

    def _open_rows(self) -> tuple[str, ...]:
        return self.inspector.expanded if hasattr(self, 'inspector') else ()

    def _inspector_row_toggled(self, tool: str, opened: bool) -> None:
        """A row that opens shows the current clip at once (its tool need not be the active one)."""
        sequence = self._preview_sequence() if opened and tool in ('trim', 'retime') else None
        if sequence is not None:
            (self.trim_editor if tool == 'trim' else self.retime_editor).set_context(sequence, self._settings())

    def _rail_tool(self, tool: str) -> bool:
        """A rail tool changes what the pointer does: it selects the tool, opens its row and arms it."""
        if tool == 'trim': self._set_timeline_tool('trim')   # the Trim panel and the timeline's Trim mode go together
        self._select_edit_tool(tool)
        self.inspector.open(tool)
        self.inspector.reveal(tool)
        self._turn_on_tool(tool)
        if tool == 'crop' and self.tabs['Framing'].get_active() and self.framing_tool.get_active_id() == 'crop':
            self._begin_draw_crop()
        elif tool == 'straighten' and hasattr(self.straighten_editor, 'arm'):
            self.straighten_editor.arm()
        self._update_viewer_cursor()
        return True

    def _inspector_tool(self, tool: str) -> bool:
        """Opening a tool's Inspector row selects it and turns it on, like its rail icon."""
        self._select_edit_tool(tool)
        self._turn_on_tool(tool)
        return True

    def _reset_tool(self, tool: str) -> None:
        """A row's Reset returns that tool's settings on the active clip to their defaults, as one undo step.

        A tool's settings are the RenderSettings fields named after it; Trim also owns the end hold."""
        if self._rendering:
            self._toast("Wait for the export to finish before resetting a correction."); return
        if self._preview_sequence() is None: return
        prefixes = ('trim_', 'hold_') if tool == 'trim' else (tool + '_',)
        defaults = RenderSettings()
        current = self._settings()
        changes = {f.name: getattr(defaults, f.name) for f in fields(RenderSettings)
                   if f.name == tool or f.name.startswith(prefixes)}
        if all(getattr(current, name) == value for name, value in changes.items()): return
        self._set_timing_settings(replace(current, **changes), preview=False)
        self._apply_project(self.history.current)   # refresh every editor and the viewers, as Undo does

    def _turn_on_tool(self, tool: str) -> None:
        """Choosing a tool turns it on (its own neutral defaults, one undo step); the row switch turns it off.
        Trim and Retime have no switch and are simply opened."""
        switch = self.inspector.rows[tool].switch if hasattr(self, 'inspector') and tool in self.inspector.rows else None
        if switch is not None and switch.get_sensitive() and not switch.get_active():
            switch.set_active(True)

    def _set_timeline_tool(self, mode: str) -> None:
        """Select, Trim or Blade: what the pointer does on the timeline's clips, independent of the viewer tool."""
        self._timeline_tool = mode
        if hasattr(self, 'timeline_editor'):
            self.timeline_editor.sync_tool()
            self.timeline_editor.area.grab_focus()

    def _edit_clip_timing(self, ref, operation, message) -> bool:
        """Apply a cuts.py operation ``operation(settings, frame_count)`` to any clip as one undo step.

        The active clip goes through the window's timing state; another clip is edited in the project directly,
        so a cut made with the Blade does not move the playhead or change the shown clip."""
        if self._rendering:
            self._toast("Wait for the export to finish before editing cuts."); return False
        sequence = next((s for s in self.sequences if SequenceRef.of(s) == ref), None)
        if sequence is None: return False
        try:
            if ref == self.active_ref:
                self._set_timing_settings(operation(self._settings(), sequence.frame_count))
            else:
                project = self._project_from_ui()
                settings = operation(project.settings_for(ref), sequence.frame_count)
                timings = dict(project.timings); timings[ref] = Timing.of(settings)
                self.history.commit(replace(project, timings=tuple(timings.items())))
                self._refresh_document_state()
        except ValueError as error:
            self._toast(str(error)); return False
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()
        self._toast(message)
        return True

    def _playhead_source(self):
        """(sequence, source frame under the playhead, reason) for the active clip; the frame is None with a reason."""
        sequence = self._preview_sequence()
        if sequence is None or not self._preview_frames:
            return None, None, "Choose a clip first."
        timing = self._preview_timing
        if timing is None:  # Framing browses source frames: the frame on screen
            return sequence, self._preview_index, None
        local = min(self._preview_index, timing.output_frames - 1)
        if local >= timing.moving_frames:
            return sequence, None, "The playhead is on the end hold; move it onto the clip's frames."
        return sequence, timing.source_index(local), None

    def _edit_cuts(self, operation, message) -> bool:
        """Apply a cuts.py operation at the playhead to the active clip (one undo step)."""
        if self._rendering:
            self._toast("Wait for the export to finish before editing cuts."); return False
        sequence, source, reason = self._playhead_source()
        if source is None:
            self._toast(reason); return False
        try:
            settings = operation(self._settings(), sequence.frame_count, source)
        except ValueError as error:
            self._toast(str(error)); return False
        self._set_timing_settings(settings)
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()
        self._toast(message.format(frame=source + 1))
        return True

    def _toggle_marker(self) -> bool:
        """M: add a marker on the source frame under the playhead, or remove the one already there (one undo step)."""
        if self._rendering:
            self._toast("Wait for the export to finish before editing markers."); return False
        _sequence, source, reason = self._playhead_source()
        if source is None:
            self._toast(reason); return False
        project = self._project_from_ui()
        markers = project.markers_for(self.active_ref)
        added = source not in markers
        self.history.commit(project.with_markers(self.active_ref, (*markers, source) if added
                                                 else tuple(m for m in markers if m != source)))
        self._refresh_document_state()
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()
        self._toast(f"Marker {'added at' if added else 'removed from'} frame {source + 1}.")
        return True

    # --- Transform: Position, Zoom, Rotation and Flip, per clip or per piece ------------------------------------
    def _playhead_piece(self):
        """(index, count) of the piece under the playhead; index None when the frame is cut away or unknown."""
        sequence, source, _reason = self._playhead_source()
        if sequence is None: return None, 1
        try: pieces = TimingMap(self._settings(), sequence.frame_count).pieces
        except ValueError: return None, 1
        index = next((i for i, (a, b) in enumerate(pieces) if source is not None and a <= source < b), None)
        return index, len(pieces)

    def _sync_transform_editor(self) -> None:
        """Give the Transform editor the clip, canvas and piece under the playhead (only when they change)."""
        sequence, settings = self._preview_sequence(), self._settings()
        try: canvas = framing_domain(settings, self._preview_size)[2:] if self._preview_size else None
        except ValueError: canvas = None
        index, count = self._playhead_piece()
        selected = getattr(getattr(self, 'timeline_editor', None), 'selected', None)
        if selected and sequence is not None and count > 1 and selected[0] == self.active_ref:
            try: pieces = TimingMap(settings, sequence.frame_count).pieces
            except ValueError: pieces = ()
            index = next((i for i, (first, _end) in enumerate(pieces) if first == selected[1]), index)  # what is selected
        key = (sequence, Transform.of(settings), canvas, index, count)
        if key == getattr(self, '_transform_context', None): return
        self._transform_context = key
        self.transform_editor.set_context(sequence, settings, canvas, index, count)

    def _apply_transform(self, model, preview) -> bool:
        try:
            if self._preview_size: geometry_matrix(model.apply(self._settings()), self._preview_size, self._playhead_piece()[0])
        except ValueError as error:
            self._toast(str(error)); self._transform_context = None; self._sync_transform_editor(); return False
        self._transform = model
        if not preview: self._commit_project_from_ui(); self._refresh_edit_summaries()
        self._redraw_viewers()
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()
        return True

    def _change_cleanup(self, patch: dict) -> None:
        """Apply a clean-up editor's patch to the active clip as one undo step."""
        if self._preview_sequence() is None: return
        try:
            settings = replace(self._settings(), **patch)
            validate_cleanup(settings)
            self._set_timing_settings(settings)
        except ValueError as error:
            self._toast(str(error))
        self._sync_cleanup_editors(self._settings())
        self._refresh_edit_summaries()
        self._redraw_viewers()
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()

    def _sync_cleanup_editors(self, settings) -> None:
        for editor in getattr(self, 'cleanup_editors', {}).values():
            editor.sync(settings if self._preview_sequence() is not None else None)
        self._refresh_ramp_graph(settings)
        self._refresh_color_drift_graph()
        self._sync_stabilize(settings)

    def _sync_stabilize(self, settings) -> None:
        """Run the camera-motion analysis off the GTK thread whenever Stabilize is on and its inputs change."""
        from .stabilize import StabilizeSession, offsets_key
        if not hasattr(self, 'stabilize_graph'): return
        sequence = self._preview_sequence()
        want = sequence is not None and settings.stabilize_enabled
        key = (StabilizeSession.analysis_key(sequence, settings), offsets_key(settings)) if want else None
        graph = self.stabilize_graph
        graph.set_nodes(settings.stabilize_nodes if sequence is not None else ())
        if key == getattr(self, '_stabilize_key', None): return
        previous = getattr(self, '_stabilize_key', None)
        self._stabilize_key, self._stabilize_ready = key, None
        if getattr(self, '_stabilize_runner', None): self._stabilize_runner.cancel()
        if not hasattr(self, '_stabilize_session'): self._stabilize_session = StabilizeSession()
        # A node or smoothing edit only rewrites the offsets: keep the curves on screen meanwhile.
        fresh = key is None or previous is None or key[0] != previous[0]
        if fresh: graph.set_data(())
        if key is None:
            self.stabilize_editor.set_status('Stabilize is off.' if sequence else 'Choose a clip.')
            graph.set_message('Turn on Apply stabilize to analyze the camera motion' if sequence else 'Choose a clip')
            return
        # As Deflicker does: free the decoder and the image thread, or the pass waits behind previews at 0 %.
        if fresh: self._clear_playback(); self._cancel_still_preview()
        self.stabilize_editor.set_status('Analyzing camera motion…', 0, 0)
        if not graph.points: graph.set_message('Analyzing camera motion…')
        runner = self._stabilize_runner = FFmpegRunner()
        session, root = self._stabilize_session, self._preview_cache_root() / 'stabilize'
        def progress(n, total):
            GLib.idle_add(lambda: key == self._stabilize_key and self.stabilize_editor.set_status(
                'Analyzing camera motion…', n, total) and False)
        def work():
            try: session.prepare(sequence, settings, root, runner, progress); error = None
            except Exception as failure: error = str(failure) or 'Analysis cancelled'
            GLib.idle_add(done, error)
        def done(error):
            if key != self._stabilize_key: return False
            self._stabilize_runner = None
            if error:
                self.stabilize_editor.set_status(f'Analysis unavailable: {error}')
                graph.set_data(()); graph.set_message(f'Analysis unavailable: {error}')
            else:
                self._stabilize_ready = key
                summary = session.summary
                graph.set_data(summary.get('graph', ()), settings.trim_start, session.zoom, summary.get('frames'))
                shift_x, shift_y = summary.get('max_shift', (0., 0.))   # largest horizontal and vertical correction
                self.stabilize_editor.set_status(f"Ready · largest shift {shift_x:.0f} × {shift_y:.0f} px"
                                                 f" · {summary.get('unreliable_frames', 0):,} unsure frames"
                                                 + (f" · zoom ×{session.zoom:.2f}" if settings.stabilize_fill else '')
                                                 # Large corrections usually mean the area follows moving clouds or
                                                 # water, or Lock is holding back a slow intended move.
                                                 + (". That's a lot: track something still (draw the area on buildings"
                                                    " or the horizon), or choose Smooth." if session.zoom > 1.1 else ''))
                self._redraw_viewers()
            return False
        try: self._submit_image_work(work)
        except RuntimeError as error: done(str(error))

    def _stabilize_placement(self, settings):
        """This frame's Stabilize as a source-space texture placement (z, tx, ty): s ↦ c + z·(s − d − c), the
        renderer's S(Zc⁻¹·M⁻¹·p + d) with the shift moved inside Lens (exact without Lens, sub-pixel with it).
        None until the analysis is ready."""
        session = getattr(self, '_stabilize_session', None)
        if not settings.stabilize_enabled or session is None or self._stabilize_ready != getattr(self, '_stabilize_key', None) \
                or self._stabilize_ready is None:
            return None
        source = self._source_preview_index(self._preview_index)
        try: dx, dy = session.offset(source - settings.trim_start) if source is not None else (0., 0.)
        except (OSError, ValueError): return None
        z = session.zoom if settings.stabilize_fill and math.isfinite(session.zoom) else 1.  # inf: motion too large
        if not (math.isfinite(dx) and math.isfinite(dy)): return None
        cx, cy = self._preview_size[0] / 2, self._preview_size[1] / 2
        return z, cx - z * (dx + cx), cy - z * (dy + cy)

    def _refresh_color_drift_graph(self) -> None:
        """Feed the Colour drift graph from the exposure session's colour analysis; cheap, so call it often."""
        editor = getattr(self, 'cleanup_editors', {}).get('color_drift')
        deflicker = getattr(self, 'deflicker_editor', None)
        if editor is None or deflicker is None: return
        wanted = deflicker._wanted
        if deflicker.ready:
            points, self._color_drift_analysis = deflicker.session.color_graph, wanted[0]
        elif wanted is not None and deflicker._failed_key != wanted and wanted[0] == getattr(self, '_color_drift_analysis', None):
            points = editor.points   # a node or strength edit rewrites only the curve: keep the graph usable meanwhile
        else:
            points = ()
        settings = deflicker.settings
        status = ('' if points or settings is None or not settings.color_drift_enabled
                  else f'Analysis unavailable: {deflicker._error}' if deflicker._error else 'Analysing the colour balance…')
        key = (id(points), status)
        if key == getattr(self, '_color_drift_graph_key', None): return
        self._color_drift_graph_key = key
        editor.set_points(points); editor.set_status(status)

    def _colour_analysis(self):
        """(fraction, text) while the colour pass Colour drift waits on runs, else None."""
        editor, deflicker = getattr(self, 'cleanup_editors', {}).get('color_drift'), getattr(self, 'deflicker_editor', None)
        if editor is None or deflicker is None or editor.settings is None or not editor.settings.color_drift_enabled: return None
        if deflicker._wanted is None or deflicker.ready or deflicker._failed_key == deflicker._wanted: return None
        return deflicker.progress.get_fraction(), f"Analysing colour balance · {deflicker.progress.get_text() or 'starting…'}"

    def _sync_colour_progress(self) -> None:
        """Colour drift's row follows its analysis pass, then falls back to proxy and effect building."""
        analysis = self._colour_analysis()
        if analysis is not None: self.cleanup_editors['color_drift'].set_progress(*analysis)
        else: self._refresh_cache_views()

    def _refresh_ramp_graph(self, settings) -> None:
        """Read the camera exposure steps off the GTK thread; only the newest request is shown."""
        if not hasattr(self, 'ramp_editor'): return
        # Reading every frame's camera settings is only worth it while Exposure ramp is in use.
        if not (settings.ramp_enabled or getattr(self, '_cleanup_tool', None) == 'ramp'): return
        sequence = self._preview_sequence()
        key = (sequence and SequenceRef.of(sequence), settings.trim_start, settings.trim_end, settings.trim_cuts, settings.ramp_window)
        if key == getattr(self, '_ramp_key', None): return
        self._ramp_key = key
        if sequence is None: self.ramp_editor.set_points(()); return
        def work():
            from .ramp import graph_points
            try: points, error = graph_points(sequence, settings), None
            except (OSError, ValueError) as failure: points, error = (), str(failure)
            GLib.idle_add(done, points, error)
        def done(points, error):
            if key != self._ramp_key: return False
            self.ramp_editor.set_points(points)
            self.ramp_editor.set_status(error or ('' if points else 'These photos carry no shutter, ISO or aperture data.'))
            return False
        try: self._submit_image_work(work)
        except RuntimeError: pass

    def _change_transform(self, preview=False, **fields) -> bool:
        """The clip's Transform values; ``preview`` (during a viewer drag) skips the undo step."""
        return self._apply_transform(replace(self._transform, **fields), preview)

    def _change_transform_piece(self, index, values, preview=False) -> bool:
        """Override one piece's Transform (``values`` a dict of TransformValues fields), or None to reset it."""
        from .transform import TransformValues, with_piece
        settings = self._settings()
        try: pieces = with_piece(settings, index, None if values is None else TransformValues(**values))
        except ValueError as error:
            self._toast(str(error)); return False
        return self._apply_transform(replace(self._transform, transform_pieces=pieces), preview)

    def _transform_canvas_point(self, x, y):
        """Result-viewer pointer → canvas pixels (origin at the effective canvas's top-left)."""
        settings = stage_settings(self._settings(), 'transform', output=True)
        _ox, _oy, rw, rh = framing_domain(settings, self._preview_size)
        area = self.output_area
        vx, vy, scale = self._viewer_geometry(area, area.get_width(), area.get_height(), rw, rh)
        return (x - vx) / scale, (y - vy) / scale

    def _transform_drag(self, gesture, x, y, phase) -> bool:
        """Transform on the Result viewer: drag moves, Shift+drag rotates. True when the Transform took it."""
        if not (self.tabs['Framing'].get_active() and self.framing_tool.get_active_id() == 'transform'
                and self.preview_pixbuf is not None):
            return False
        editor = self.transform_editor
        if phase == 'begin':
            self.play_button.set_active(False)
            self._transform_start = self._transform_canvas_point(x, y)
            editor.drag_begin()
        elif getattr(self, '_transform_start', None) is not None:
            ok, sx, sy = gesture.get_start_point()
            current = self._transform_canvas_point(sx + x, sy + y)
            rotate = bool(gesture.get_current_event_state() & Gdk.ModifierType.SHIFT_MASK)
            editor.drag_update(self._transform_start, current, rotate)
            if phase == 'end':
                editor.drag_end(); self._transform_start = None
        return True

    def _transform_scroll(self, controller, _dx, dy) -> bool:
        """Ctrl+scroll on the Result viewer zooms the Transform."""
        if not (self.tabs['Framing'].get_active() and self.framing_tool.get_active_id() == 'transform'):
            return False
        if not controller.get_current_event_state() & Gdk.ModifierType.CONTROL_MASK: return False
        steps = 1 if dy > 0 else -1 if dy < 0 else 0
        return self.transform_editor.scroll_zoom(steps)

    def _split_at_playhead(self) -> bool:
        from .cuts import split
        return self._edit_cuts(split, "Split at frame {frame}.")

    def _remove_piece_at_playhead(self) -> bool:
        from .cuts import remove_piece
        return self._edit_cuts(remove_piece, "Removed the piece at frame {frame}. Undo restores it.")

    def _update_viewer_cursor(self) -> None:
        """Each viewer tool shows its own cursor where it works: Crop and Level on Source, Pan/Zoom moves the
        frames on Source, Warp drags mesh points on Result, Deflicker draws its reference area."""
        if not hasattr(self, 'preview_area'): return
        from .cursors import cursor
        framing, timing = self.tabs['Framing'].get_active(), self.tabs['Timing'].get_active()
        tool = self.framing_tool.get_active_id() if framing else None
        source = (cursor('crop') if tool == 'crop' else cursor('level') if tool == 'straighten'
                  else Gdk.Cursor.new_from_name('move', None) if tool == 'pan_zoom'
                  else Gdk.Cursor.new_from_name('crosshair', None) if timing and self.deflicker_tool.get_active() else None)
        self.preview_area.set_cursor(source)
        self.output_area.set_cursor(Gdk.Cursor.new_from_name('crosshair', None) if tool == 'warp'
                                    else Gdk.Cursor.new_from_name('move', None) if tool == 'transform' else None)

    def _select_edit_tool(self, tool: str) -> bool:
        from .inspector_ui import FRAME_TOOLS
        if tool in FRAME_TOOLS:
            if self.framing_tool.get_active_id() != tool: self.framing_tool.set_active_id(tool)
            if not self.tabs['Framing'].get_active(): self.tabs['Framing'].set_active(True)
        else:
            # Exposure ramp, Colour drift and Denoise have no viewer interaction: they show the output preview.
            self._cleanup_tool = tool if tool in CLEANUP_TIME_TOOLS else None
            {'trim': self.trim_tool, 'retime': self.retime_tool, 'deflicker': self.deflicker_tool}.get(tool, self.retime_tool).set_active(True)
            if not self.tabs['Timing'].get_active(): self.tabs['Timing'].set_active(True)
        self._sync_edit_tool()
        return True

    def _sync_edit_tool(self) -> None:
        """Rail, Inspector, curve panel and viewer bar follow the tool actually shown (refusals included)."""
        if not hasattr(self, 'inspector'): return
        page = self.workspace.get_visible_child_name()
        timing = page == 'Timing'
        if timing:
            tool = 'trim' if self.trim_tool.get_active() else 'retime' if self.retime_tool.get_active() else 'deflicker'
            if tool == 'retime' and getattr(self, '_cleanup_tool', None): tool = self._cleanup_tool
        else:
            tool = self.framing_tool.get_active_id() or 'crop'
        self.tool_rail.set_active(tool)
        self.inspector.set_active(tool)
        self._update_viewer_cursor()
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync_tool()
        curve = timing and tool in ('retime', 'deflicker', 'ramp', 'color_drift') or tool == 'stabilize'
        self.curve_panel.set_visible(curve)
        if curve:
            self.curve_stack.set_visible_child_name(tool)
            if tool == 'ramp':
                try: self._refresh_ramp_graph(self._settings())
                except ValueError: pass
            self.curve_title.set_label({'retime': 'Speed curve', 'deflicker': 'Brightness', 'ramp': 'Exposure ramp',
                                        'color_drift': 'Colour drift',
                                        'stabilize': 'Camera motion'}[tool])
            self.curve_subtitle.set_label({'retime': 'Output speed over clip source time',
                                           'deflicker': 'Measured and corrected brightness per frame',
                                           'ramp': 'Camera exposure settings (steps) and the smoothed ramp. Double-click to add a node, drag it to adjust',
                                           'color_drift': 'Each frame warmer (orange) or cooler (blue) than the corrected trend (white); strips show the colour before and after. Double-click to add a node, drag it to adjust',
                                           'stabilize': 'Camera path (grey), motion kept (cyan), shake removed (shaded),'
                                                        ' unsure frames (amber). Double-click to add a node, drag it to '
                                                        'reshape what is kept'}[tool])
        for widget in (self.view_mode_box, self.compare_button, self.guides_button, self.framing_transfer):
            widget.set_visible(not timing)
        # Crop, Pan/Zoom and Level handles are on Source; the Warp mesh is on Result.
        blocked = {'source'} if tool in ('warp', 'transform') else {'wipe', 'result', 'reference'} if tool in ('crop', 'pan_zoom', 'straighten') else set()
        for mode, button in self.view_modes.items():
            button.set_sensitive(mode not in blocked)
            button.set_tooltip_text(button.get_tooltip_text().split(' (')[0] +
                                    (' (not available: this tool edits on the other viewer)' if mode in blocked else ''))
        if not timing and self._view_mode in blocked:
            self.view_modes['split'].set_active(True)
        self.timing_info.set_visible(timing)
        self._apply_view_mode()

    def _set_view_mode(self, mode: str) -> None:
        self._view_mode = mode
        if self.split_button.get_active() != (mode == 'wipe'): self.split_button.set_active(mode == 'wipe')
        if mode == 'reference' and not self._set_reference():  # entering Reference keeps the frame shown now
            self.view_modes['split'].set_active(True); return
        self._apply_view_mode()
        self._redraw_viewers()

    def _sync_view_modes(self) -> None:
        # split_button may be set directly (tests, keyboard); keep the segmented control truthful.
        if self.split_button.get_active(): self.view_modes['wipe'].set_active(True)
        elif self._view_mode == 'wipe': self.view_modes['split'].set_active(True)

    def _apply_view_mode(self) -> None:
        if not hasattr(self, 'view_modes'): return
        if self.workspace.get_visible_child_name() != 'Framing':
            self.source_column.set_visible(True)  # Timing and Sequences show one viewer
            self.reference_controls.set_visible(False)
            return
        mode = self._view_mode
        self.reference_controls.set_visible(mode == 'reference')
        self.source_column.set_visible(mode in ('source', 'split'))
        self.output_column.set_visible(mode != 'source')
        span = self.viewer_pair.get_layout_manager().get_layout_child(self.source_column)
        span.set_column_span(2 if mode == 'source' else 1)
        self._redraw_viewers()

    def _refresh_edit_summaries(self) -> None:
        if not hasattr(self, 'inspector'): return
        from .inspector_ui import summaries
        from .timeline import edit_kinds
        sequence = self._preview_sequence()
        try:
            settings = self._settings()
        except ValueError:
            return
        count = sequence.frame_count if sequence else None
        applied = edit_kinds(settings, frame_count=count)
        self.inspector.set_summaries(summaries(settings, count), applied)
        self.tool_rail.set_applied(applied)
        if sequence is None:
            self.inspector.set_clip('No clip', '', None); return
        size = self._preview_size
        meta = f'{count:,} frames · {settings.input_fps:g} fps' + (f' · {size[0]} × {size[1]}' if size else '')
        self.inspector.set_clip(sequence.frames[0].stem, meta, None)

    def _show_framing_tool(self):
        if getattr(self, '_restoring_tool', False): return
        if not self._finish_crop_entry():
            # Refused (e.g. an invalid crop field): stay on the tool whose editor holds the error.
            shown = getattr(self, '_framing_tool_shown', None)
            if shown and shown != self.framing_tool.get_active_id():
                self._restoring_tool = True
                try: self.framing_tool.set_active_id(shown)
                finally: self._restoring_tool = False
            self._sync_edit_tool()
            return
        self._framing_tool_shown = self.framing_tool.get_active_id()
        self.play_button.set_active(False)
        self._viewports.clear()
        self._cancel_detail()
        self._update_preview()
        self.pan_zoom_editor.sync()
        self.straighten_editor.sync()
        self._sync_edit_tool()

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
        self._sync_edit_tool()

    def _set_timing_settings(self, settings: RenderSettings, commit=True, preview=True) -> None:
        """Apply the active clip's timing; ``preview=False`` (live trim drags under the trim view) skips decoding
        the viewer frame and only relays the timeline."""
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
        if preview: self._update_preview()
        elif hasattr(self, 'timeline_editor'): self.timeline_editor.sync()

    # --- Trim view: the frames either side of an edit while Trim drags on the timeline ----------------------
    _TRIM_TITLES = {'roll': ('Outgoing · out', 'Incoming · in'), 'ripple': ('Outgoing · out', 'Incoming · in'),
                    'slip': ('Piece · first', 'Piece · last'),
                    'slide': ('Previous · out', 'Piece · first', 'Piece · last', 'Next · in')}

    def _trim_view_begin(self, kind, index, side, settings) -> None:
        self._trim_state = (kind, index, side)
        self._trim_textures = OrderedDict()   # (ref, source frame) -> texture, for this drag
        self._trim_pending = set()
        self.trim_view.set_mode(kind.capitalize())
        self._trim_view_update(settings)
        self.trim_view.set_visible(True)

    def _trim_view_end(self) -> None:
        self._trim_state = None
        if hasattr(self, 'trim_view'): self.trim_view.set_visible(False)
        self._update_preview()   # back to the playhead frame

    def _trim_frames(self, settings):
        """[(title, source frame, moving)] the trim view shows for the current edit."""
        sequence = self._preview_sequence()
        kind, index, side = self._trim_state
        pieces = TimingMap(settings, sequence.frame_count).pieces
        last = len(pieces)
        titles = self._TRIM_TITLES[kind]
        if kind in ('roll', 'ripple'):
            if index == 0: return [('Clip · in', pieces[0][0], True)]
            if index == last: return [('Clip · out', pieces[-1][1] - 1, True)]
            out, into = pieces[index - 1][1] - 1, pieces[index][0]
            return [(titles[0], out, kind == 'roll' or side == 'out'), (titles[1], into, kind == 'roll' or side == 'in')]
        piece = pieces[index]
        if kind == 'slip':
            return [(titles[0], piece[0], True), (titles[1], piece[1] - 1, True)]
        return [(titles[0], pieces[index - 1][1] - 1, True), (titles[1], piece[0], False),
                (titles[2], piece[1] - 1, False), (titles[3], pieces[index + 1][0], True)]

    def _trim_view_update(self, settings=None) -> None:
        if getattr(self, '_trim_state', None) is None: return
        from .timeline_ui import format_timecode
        from .trim_view import Pane
        settings = settings or self._settings()
        self._trim_settings = settings
        sequence, ref = self._preview_sequence(), self.active_ref
        timing = TimingMap(settings, sequence.frame_count)
        panes, self._trim_wanted = [], False
        for title, frame, moving in self._trim_frames(settings):
            kept = timing.kept_position(frame)
            tick = timing.source_tick(kept) if kept is not None else 0
            caption = f'Frame {frame + 1:,} · {format_timecode(tick, settings.output_fps)}'
            panes.append(Pane(title, caption, self._trim_texture(ref, sequence, frame), moving))
        self.trim_view.set_panes(panes)

    def _trim_texture(self, ref, sequence, frame):
        """A frame for the trim view: from proxies when built (instant), else decoded small in the background."""
        key = (ref, frame)
        cache = self._trim_textures
        if key in cache:
            cache.move_to_end(key); return cache[key]
        manager = getattr(self, '_scrub_cache', None)
        hit = None
        if manager is not None and manager.clip(ref) is not None:
            try: hit = manager.peek(ref, frame)
            except (OSError, ValueError): hit = None
            if hit is None and not self._trim_wanted:  # one window at a time: asking for all would cancel each other
                self._trim_wanted = True; manager.want(ref, frame); self._schedule_fill(0)
        if hit is not None:
            texture = _frame_images(*hit[:3])[1]
        else:
            texture = None
            if key not in self._trim_pending:  # decode it now; a proxy that lands first wins
                self._trim_pending.add(key)
                if getattr(self, '_trim_executor', None) is None:
                    self._trim_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='trim-view')
                self._trim_executor.submit(self._trim_decode, key, sequence.frames[frame])
            return None
        cache[key] = texture
        while len(cache) > 48: cache.popitem(last=False)   # a drag passes many frames; keep recent ones
        return texture

    def _trim_decode(self, key, path):
        """Trim-view thread: a viewer-sized decode (the JPEG loader scales while decoding), newest wanted first."""
        if getattr(self, '_trim_state', None) is None: return
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 1024, 1024, True)
            pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
            texture = Gdk.Texture.new_for_pixbuf(pixbuf)
        except GLib.Error:
            texture = None
        GLib.idle_add(self._trim_decoded, key, texture)

    def _trim_decoded(self, key, texture):
        if getattr(self, '_trim_state', None) is None: return False
        self._trim_pending.discard(key)
        if texture is not None:
            self._trim_textures[key] = texture
            self._trim_view_update(getattr(self, '_trim_settings', None))
        return False

    def _drop_folder(self, _target, file, _x, _y) -> bool:
        path = file.get_path()
        if not path:
            return False
        self.input_entry.set_text(path)
        self._scan()
        return True

    def _settings(self) -> RenderSettings:
        frozen = getattr(self, '_frozen_settings', None)
        if frozen is not None:
            return frozen  # inside one light scrub step: nothing but the frame index changed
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
            **asdict(getattr(self, '_transform', Transform())),
            **asdict(getattr(self, '_warp', Warp())),
            **asdict(getattr(self, '_lens', Lens())),
            trim_start=self._trim_start, trim_end=self._trim_end, hold_seconds=self._hold_seconds,
            trim_cuts=self._trim_cuts, trim_splits=self._trim_splits,
            hold_saved_seconds=self._hold_saved_seconds,
            retime_enabled=self.retime_enabled.get_active(),
            retime_speed=self.retime_speed.get_value(),
            retime_preset=self.retime_preset.get_active_id() or "linear",
            retime_nodes=self._retime_nodes,
            deflicker_enabled=self._deflicker_enabled, deflicker_strength=self._deflicker_strength,
            deflicker_window=self._deflicker_window, deflicker_region=self._deflicker_region,
            **getattr(self, '_cleanup', {}),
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
        self._transform = Transform.of(settings)
        self._warp = Warp.of(settings)
        self._lens = Lens.of(settings)
        self._trim_start, self._trim_end, self._hold_seconds = settings.trim_start, settings.trim_end, settings.hold_seconds
        self._trim_cuts, self._trim_splits = settings.trim_cuts, settings.trim_splits
        self._hold_saved_seconds = settings.hold_saved_seconds
        self._retime_nodes = settings.retime_nodes
        self._deflicker_enabled, self._deflicker_strength = settings.deflicker_enabled, settings.deflicker_strength
        self._deflicker_window, self._deflicker_region = settings.deflicker_window, settings.deflicker_region
        self._cleanup = {name: getattr(settings, name) for name in CLEANUP_FIELDS}
        spots = settings.spots if settings.spots_enabled else ()
        if spots != getattr(self, '_still_spots', ()):
            self._still_spots = spots
            if self._preview_path is not None and hasattr(self, 'preview_area'):
                GLib.idle_add(lambda: self._preview_path is not None and self._request_still_preview(self._preview_path) and False)
        if hasattr(self, 'cleanup_editors'): self._sync_cleanup_editors(settings)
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
        # Export checkboxes and undo change inclusion outside Import; keep its cards and Review in step.
        self.import_selection.set_selection(selected, Gtk.Bitset.new_range(0, len(self.sequences)))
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
            # The whole card shows inclusion (border and background), not only the small checkbox.
            # Disconnected at teardown: the closure holds the card, a cycle through GTK that Python cannot collect.
            item.style_handler = item.check.connect("notify::active", lambda check, _p: (
                card.add_css_class if check.get_active() else card.remove_css_class)("selected"))
            overlay.add_overlay(item.check)
            item.proxy_badge = Gtk.Label(visible=False, halign=Gtk.Align.END, valign=Gtk.Align.START,
                                         margin_end=8, margin_top=8, css_classes=['proxy-badge', 'numeric'])
            overlay.add_overlay(item.proxy_badge)
            card.append(overlay)
        else:
            item.proxy_badge = None
            card.append(item.picture)
        item.title_label = Gtk.Label(xalign=0, ellipsize=3, css_classes=["heading" if sequence_card else "monospace"])
        item.subtitle_label = Gtk.Label(xalign=0, ellipsize=3,
                                        css_classes=["dim-label", "monospace"] if sequence_card else ["dim-label"])
        # Sequence facts: frame count, format, size; then duration, interval, capture span, disk size, camera.
        item.detail_label = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label", "caption"])
        item.more_label = Gtk.Label(xalign=0, ellipsize=3, css_classes=["dim-label", "caption"])
        if sequence_card:
            for label in (item.title_label, item.subtitle_label, item.detail_label, item.more_label):
                label.set_margin_start(8)
            item.more_label.set_margin_bottom(8)
        item.text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
        for label in (item.title_label, item.subtitle_label, item.detail_label, item.more_label):
            item.text_box.append(label)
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
        facts, more = card_details(sequence, self._settings().output_fps, cached=True)  # warmed by the scan worker
        facts = facts or f"{sequence.frame_count:,} frames"
        lines = (facts, more, '') if sequence_card else (f"Sequence {sequence.frames[0].stem}", facts, more)
        for label, text in zip((item.subtitle_label, item.detail_label, item.more_label), lines):
            label.set_label(text); label.set_visible(bool(text)); label.set_tooltip_text(text or None)
        if item.check is not None:
            item.check.set_tooltip_text(f"Import {caption}")
            item.check.set_active(self.import_selection.is_selected(item.get_position()))
        if item.proxy_badge is not None: self._set_proxy_badge(item.proxy_badge, item.get_item().ref, item.get_child())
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
            item.check.disconnect(item.style_handler)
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
        if getattr(self, '_fill_retry', None):
            GLib.source_remove(self._fill_retry); self._fill_retry = None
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
        if getattr(self, '_prefetch_executor', None) is not None:
            self._prefetch_executor.shutdown(wait=False, cancel_futures=True); self._prefetch_executor = None
        if getattr(self, '_finished_executor', None) is not None:
            self._finished_executor.shutdown(wait=False, cancel_futures=True); self._finished_executor = None
        for timer in ('_finished_retry', '_finished_ram_timer'):
            if getattr(self, timer, None): GLib.source_remove(getattr(self, timer)); setattr(self, timer, None)
        if getattr(self, '_finished_cache', None) is not None or _FINISHED_RAM.frames:
            self._discard_finished_cache()   # stops its builder and releases the RAM frames
        close_still_worker()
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
                for sequence in sequences:  # warm the card facts here so binding cards never reads headers on the GTK thread
                    if cancel.is_set(): break
                    card_details(sequence)
                result = project.input_folder, project, sequences, missing, binding, loaded_project
        except Exception as failure:
            error = "File operation is outside the configured file roots." if isinstance(failure, PermissionError) and request.scope else str(failure)
        GLib.idle_add(self._scan_done, generation, request, result, error)

    def _scan_done(self, generation, request, result, error) -> bool:
        self._scan_active = None
        if hasattr(self, "folder_tree"): GLib.idle_add(self._sync_folder_tree)  # after the summary updates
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
                    self._proxy_hold = self._proxy_on_demand = False  # Review builds every chosen sequence
                    self._proxy_check, self._proxy_ready_refs = None, set()
                    project = replace(project, active_sequence=self.active_ref)
                    self._remember_folder("last-input-folder", root)
                if request.kind == "open":
                    self._proxy_hold, self._proxy_check, self._proxy_on_demand, self._proxy_ready_refs = True, None, False, set()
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
                    if request.kind == "open": self._release_proxy_hold()  # relinking comes first; proxies build as usual
                    self._show_missing_paths(missing)
                elif request.kind == "open":
                    self._toast(f"Opened {request.path.name}.")
                    self._check_proxies_on_open()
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
        self._discard_scrub_cache()  # export owns the decoder and memory budget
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
        if self._playback_building or self._still_runner or self._playback_closing or getattr(self, '_scrub_closing', 0):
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
        self._remember_window_state()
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

    def _remember_window_state(self) -> None:
        """Window state, not a preference: write it quietly so closing does not refresh the UI."""
        store, handler = self.settings_store, self._preferences_handler
        if store is None: return
        if handler: store.handler_block(handler)
        try:
            schema = store.props.settings_schema  # an older installed schema lacks these keys
            if schema.has_key("window-maximized"):
                store.set_boolean("window-maximized", self.is_maximized())
            # The unmaximized size: GTK keeps it as the default size while the window is maximized.
            width, height = self.get_default_size() if self.is_maximized() else (self.get_width(), self.get_height())
            if schema.has_key("window-width") and width > 0 and height > 0:
                store.set_int("window-width", width); store.set_int("window-height", height)
        finally:
            if handler: store.handler_unblock(handler)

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

    def _refresh_free_space(self, folder: str) -> None:
        if not hasattr(self, "free_space"): return
        try:
            free = shutil.disk_usage(Path(folder).expanduser()).free if folder.strip() else None
        except OSError:
            free = None
        self.free_space.set_label(f"Free space at destination  {GLib.format_size(free)}" if free is not None else "")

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
        self._refresh_free_space(project.output_folder)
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
        item.columns = {}
        for key, chars in self._ORDER_COLUMNS:
            label = Gtk.Label(xalign=0, width_chars=chars, max_width_chars=chars, ellipsize=3,
                              css_classes=['numeric'] + (['dim-label'] if key == 'edits' else []))
            item.columns[key] = label; row.append(label)
        item.proxy_badge = Gtk.Label(visible=False, valign=Gtk.Align.CENTER, css_classes=['proxy-badge', 'numeric'],
                                     tooltip_text='Proxy media: a small copy for smooth scrubbing and playback')
        row.append(item.proxy_badge)
        item.move_up = Gtk.Button(icon_name='go-up-symbolic', tooltip_text='Move sequence earlier', valign=Gtk.Align.CENTER)
        item.move_down = Gtk.Button(icon_name='go-down-symbolic', tooltip_text='Move sequence later', valign=Gtk.Align.CENTER)
        for button, step in ((item.move_up, -1), (item.move_down, 1)):
            button.connect('clicked', lambda _, d=step: self._move_sequence(item.get_item().ref, d) if item.get_item() else None)
            row.append(button)
        self.order_drag.attach(row, item)
        item.set_child(row)

    # Sequence table columns (prototype #media pool): key, width in characters.
    _ORDER_COLUMNS = (('frames', 8), ('resolution', 11), ('rate', 7), ('duration', 9), ('edits', 22))
    _ORDER_TITLES = {'frames': 'Frames', 'resolution': 'Resolution', 'rate': 'Rate', 'duration': 'Duration', 'edits': 'Edits'}

    def _order_columns(self, ref, sequence) -> dict[str, str]:
        from .timeline import EDIT_KINDS, edit_kinds
        from .timeline_ui import BADGES
        from .sequence_facts import resolution
        size = resolution(sequence)
        size = f'{size[0]} × {size[1]}' if size else '—'
        try:
            settings = self.history.current.settings_for(ref)
            duration = f'{TimingMap(settings, sequence.frame_count).duration:.2f} s'
            kinds = edit_kinds(settings, frame_count=sequence.frame_count)
        except ValueError:
            return {'frames': f'{sequence.frame_count:,}', 'resolution': size, 'rate': '', 'duration': '', 'edits': ''}
        return {'frames': f'{sequence.frame_count:,}', 'resolution': size, 'rate': f'{settings.input_fps:g} fps', 'duration': duration,
                'edits': ' · '.join(BADGES[kind] for kind in EDIT_KINDS if kind in kinds) or '—'}

    def _bind_order_row(self, _factory, item) -> None:
        self.order_drag.bind(item.get_child(), item)
        sequence = item.get_item().sequence
        self._thumbnail_areas.add(item.picture)
        if not hasattr(self, '_bound_order_items'): self._bound_order_items = weakref.WeakSet()
        self._bound_order_items.add(item)
        self._bind_order_inclusion(item)
        item.order_label.set_label(sequence.frames[0].stem)
        item.order_info.set_label(f'{sequence.frame_count:,} frames · {sequence.directory.name}')
        for key, text in self._order_columns(item.get_item().ref, sequence).items():
            item.columns[key].set_label(text); item.columns[key].set_tooltip_text(text)
        self._set_proxy_badge(item.proxy_badge, item.get_item().ref, item.get_child())
        item.move_up.set_sensitive(item.get_position()>0)
        item.move_down.set_sensitive(item.get_position()+1<self.order_model.get_n_items())
        item.picture.queue_draw()

    def _bind_order_inclusion(self, item) -> None:
        ref = item.get_item().ref
        included = ref in (getattr(self, '_order_included', None) or ())
        selected = self.history.current.selected_sequences
        item.number.set_label(str(selected.index(ref) + 1) if included and ref in selected else '—')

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
        refs = list(project.display_order)
        source = next((SequenceRef.of(seq) for seq in self.sequences if str(seq.frames[0]) == value), None)
        target = item.get_item().ref
        if source not in refs or target not in refs: return False
        project = project.move_sequence_to(source, refs.index(target))
        self.history.commit(project)
        self._refresh_sequence_order(); self._refresh_document_state()
        return True

    def _refresh_sequence_order(self) -> None:
        if not hasattr(self,'order_model') or not self.tabs['Sequences'].get_active():
            return
        project = self._project_from_ui()
        # The review lists the chosen sequences in output order; choosing happens on the Import cards.
        items = [_CatalogItem(self.sequences[self._sequence_indices[ref]]) for ref in project.selected_sequences if ref in self._sequence_indices]
        included = set(project.selected_sequences)
        self._syncing_order = True
        if [self.order_model.get_item(i).ref for i in range(self.order_model.get_n_items())] != [item.ref for item in items]:
            self._order_included = included
            self.order_model.splice(0,self.order_model.get_n_items(),items)
        elif included != getattr(self, '_order_included', None):
            # Only inclusion changed: update bound rows in place so focus and scroll stay put.
            self._order_included = included
            for row_item in list(getattr(self, '_bound_order_items', ())):
                if row_item.get_item() is not None: self._bind_order_inclusion(row_item)
        count = len(items)
        self.order_button.set_sensitive(count > 0 and not self._rendering)
        self.sequence_folder.set_label(f'{count} sequence{"" if count == 1 else "s"} in export')
        self.selection_summary.set_label(f'{count} in export · Change selection… to add or remove')
        # Combining needs at least two sequences; stay switchable while it is the active mode.
        combine = self.sequence_mode.buttons['combined']
        combine.set_sensitive(count >= 2 or combine.get_active())
        combine.set_tooltip_text('One video file from all sequences in order' if count >= 2
                                 else 'Combining needs at least two sequences in the export')
        active = next((i for i, item in enumerate(items) if item.ref == self.active_ref), Gtk.INVALID_LIST_POSITION)
        self.order_selection.set_selected(active)
        self._syncing_order = False

    def _set_sequence_included(self, ref, included) -> bool:
        """Export checkbox (Media table and timeline): one undo step; the clip keeps its place either way."""
        if self._rendering or not self._finish_crop_entry():
            self._toast('Wait for the export to finish.' if self._rendering else 'Finish the crop entry first.')
            self._order_included = None  # rebind rows so a refused checkbox shows the real state again
            self._refresh_sequence_order()
            return False
        current = self._project_from_ui()  # after finishing entries, so a typed value is kept
        project = current.with_included(ref, included)
        if project == current: return False
        self.play_button.set_active(False)
        if hasattr(self, 'timeline_editor'): self.timeline_editor.cancel_resume()
        editing = self.tabs['Framing'].get_active() or self.tabs['Timing'].get_active()
        if editing and not included and project.active_sequence == ref and project.selected_sequences:
            # The edit pages only show exported clips: move to the nearest one still included.
            index = {item: i for i, item in enumerate(project.display_order)}
            nearest = min(project.selected_sequences, key=lambda r: abs(index[r] - index[ref]))
            self._preview_index = 0
            project = replace(project, active_sequence=nearest)
        self.history.commit(project)
        self._apply_project(project)
        self._refresh_sequence_order(); self._refresh_document_state()
        if hasattr(self, 'timeline_editor'): self.timeline_editor.sync()
        return True

    def _move_sequence(self, ref, direction) -> None:
        project = self._project_from_ui()
        selected = list(project.selected_sequences)
        if ref in selected:
            # Step past the next exported clip, so each press changes the output order.
            neighbour = selected.index(ref) + direction
            if not 0 <= neighbour < len(selected): return
            project = project.move_sequence_to(ref, project.display_order.index(selected[neighbour]))
        else:
            project = project.move_sequence(ref, direction)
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
        self._proxy_hold = self._proxy_on_demand = False
        self._proxy_check, self._proxy_ready_refs = None, set()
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
        self.window_title.set_title(name)
        self.window_title.set_subtitle("Unsaved changes" if dirty else "Saved" if self.project_path else "")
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
        self.selection_summary.set_label(f"{included_count} in export · Change selection… to add or remove")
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

    def _light_key(self):
        """What a full preview update depends on besides the frame index."""
        return (self.active_ref, self.history.revision, self.workspace.get_visible_child_name(),
                self.framing_tool.get_active_id(), self.trim_tool.get_active(), self.retime_tool.get_active(),
                self.deflicker_tool.get_active(), id(self._preview_frames), self._preview_timing)

    def _scrub_preview(self) -> None:
        """A scrub step: when only the frame index changed since the last full update, update just the picture,
        its labels and the playhead now, and run the full update (Inspector, details, dots) once scrubbing stops."""
        if (self._applying_project or not self._preview_frames or self._wants_exposure()
                or getattr(self, '_light_done', None) != self._light_key()):
            self._update_preview()
            return
        # Settings are rebuilt (and validated) several times per redraw; within this step they cannot change.
        self._frozen_settings = getattr(self, '_light_settings', None)
        self._bounds_memo = {}
        try:
            self._scrub_step()
        finally:
            self._frozen_settings = self._bounds_memo = None
        self._schedule_full_preview()

    def _scrub_step(self):
        count = self._preview_count()
        self._preview_index = max(0, min(self._preview_index, count - 1))
        index = self._source_preview_index(self._preview_index)
        frames = self._preview_frames
        if self._preview_timing is not None and hasattr(self, "_output_positions"):
            self._output_positions[SequenceRef.of(self._preview_sequence())] = (self._preview_index, index)
        if self._preview_path != frames[index]:
            self._request_still_preview(frames[index])
        if self._preview_timing is not None:
            self.preview_label.set_label(
                f"Output frame {self._preview_index + 1} of {count}   ·   "
                f"Source frame {index + 1} of {len(frames)}   ·   {self._preview_timing.duration:.2f} s")
        elif self.tabs["Sequences"].get_active() and self.preview_pixbuf:
            self.preview_label.set_label(f"{frames[index].name}                    Frame {index + 1:03d} / {count}")
        else:
            self.preview_label.set_label(f"{frames[index].name}   ·   source frame {index + 1} of {count}")
        self._redraw_viewers()
        if hasattr(self, "timeline_editor"): self.timeline_editor.sync_position()
        if int(self.preview_slider.get_value()) != self._preview_index:
            self.preview_slider.set_value(self._preview_index)

    def _playhead_moving(self) -> bool:
        """Playing, or scrubbed within the last 150 ms (the full update is still due): the mesh fallback is drawn
        coarse until the playhead rests (EDIT_PERFORMANCE_PLAN.md §8)."""
        return self._playing or getattr(self, '_full_preview_source', None) is not None

    def _schedule_full_preview(self):
        if getattr(self, '_full_preview_source', None):
            GLib.source_remove(self._full_preview_source)
        def run():
            self._full_preview_source = None
            if not getattr(self, '_closed', False):
                self.deflicker_editor.sync_region(); self._update_preview(); self._refresh_control_sensitivity()
            return False
        self._full_preview_source = GLib.timeout_add(150, run)

    def _update_preview(self) -> None:
        self._refresh_color_drift_graph()
        if self._applying_project:
            return
        if getattr(self, '_full_preview_source', None):
            GLib.source_remove(self._full_preview_source); self._full_preview_source = None
        self._light_done = None
        self._refresh_edit_summaries()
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
        timing_tab, open_rows = self.tabs["Timing"].get_active(), self._open_rows()
        if timing_tab:
            self.timing_info.set_label(f"{sequence.frame_count:,} source frames  ·  {settings.input_fps:g} fps")
        # An open Inspector row stays current even while another tool is active.
        if (timing_tab and self.trim_tool.get_active()) or 'trim' in open_rows: self.trim_editor.set_context(sequence, settings)
        if (timing_tab and self.retime_tool.get_active()) or 'retime' in open_rows: self.retime_editor.set_context(sequence, settings)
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
        self._light_done = self._light_key()  # later index-only steps can take the light path
        self._light_settings = self._settings()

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
            # Scrubbing within one sequence keeps the last frame on screen until the new one decodes,
            # instead of flashing an empty viewer; another clip may differ in size, so it clears. Its metadata
            # (camera, lens) is kept too until the new frame's arrives: clearing it re-ran lens matching per step.
            same_sequence = previous_path is not None and previous_path in self._preview_frames and path in self._preview_frames
            if not same_sequence:
                self._preview_metadata = None
                if hasattr(self, '_show_metadata'): self._show_metadata(None)
            self._drag = None
            cache = getattr(self, '_playback_cache', None)
            if (cache is None or cache.index_of(path) is None) and not (same_sequence and self.preview_pixbuf is not None):
                self.preview_pixbuf = None
                self._preview_size = None
            self._preview_file_bytes = None
        self._still_error = None
        # Viewer-sized scrub frames carry no Spots healing (finished Output frames do): scrub on proxies and
        # decode the healed still once the playhead rests.
        if play_index is None and getattr(self, '_heal_now', None) != path and self._show_scrub_frame(path):
            if getattr(self, '_still_spots', ()): self._heal_later(path)
            return
        self._heal_now = None
        self._still_pending = (self._still_generation, path)
        self._start_still_preview()

    def _heal_later(self, path, delay=300):
        if getattr(self, '_heal_timer', None): GLib.source_remove(self._heal_timer)
        def fire():
            self._heal_timer = None
            if path == self._preview_path and not self._playing and not getattr(self, '_closed', False):
                self._heal_now = path
                self._request_still_preview(path)
            return False
        self._heal_timer = GLib.timeout_add(delay, fire)

    # --- Scrub cache: viewer-sized frames on disk for the shown clip ------------------------------------
    def _viewer_device_sizes(self, source=None):
        """Viewer sizes in device pixels, scaled to the whole source when a viewer shows only part (a crop)."""
        sizes = []
        for area in (getattr(self, 'preview_area', None), getattr(self, 'output_area', None)):
            if area is not None and area.get_mapped():
                factor, width, height = area.get_scale_factor(), area.get_width(), area.get_height()
                if width <= 1 or height <= 1: continue
                width, height = width * factor, height * factor
                bounds = self._viewer_bounds(area) if source and self._preview_size else None
                if bounds and min(bounds) > 0:
                    width, height = width * source[0] / bounds[0], height * source[1] / bounds[1]
                sizes.append((width, height))
        return sizes

    def _still_sizing(self, path):
        """(max_size, decode_scale) covering the viewers at fit; detail tiles handle zoomed-in views."""
        if any(view.scale for view in getattr(self, '_viewports', {}).values()):
            return 1280, 1  # zoomed in: the old full decode; 100 % and beyond add detail tiles
        # No file reads on the main thread (slow and network folders): until the first frame of a clip
        # reports its size, decode as before; later frames and the scrub cache use the measured size.
        size = self._preview_size if path in self._preview_frames else None
        return decode_plan(size, self._viewer_device_sizes(size))

    PROXY_WINDOW = 32  # sequences the proxy builder tracks at once; larger exports roll through in review order

    def _proxy_export(self):
        """([(ref, sequence)] exported in display order, {ref: position}, done refs) for the current project, memoised.

        Done refs (whole proxy built) belong to the catalog: a rescan or another proxy store starts them afresh."""
        project, sequences = self.history.current, self.sequences
        memo = getattr(self, '_proxy_export_memo', None)
        if memo is None or memo[0] is not project or memo[1] is not sequences:
            exported = set(project.selected_sequences)
            clips = [(ref, sequences[index]) for ref in project.display_order
                     if ref in exported and (index := self._sequence_indices.get(ref)) is not None]
            if memo is None or memo[1] is not sequences: self._proxy_done = set()
            memo = (project, sequences, clips, {ref: n for n, (ref, _) in enumerate(clips)})
            self._proxy_export_memo, self._proxy_cursor = memo, 0
        return memo[2], memo[3], getattr(self, '_proxy_done', set())

    def _scrub_clips(self):
        """[(ref, sequence)] by priority for the proxy builder, and the shown clip's ref.

        Up to PROXY_WINDOW exported sequences in review order (all of them in usual projects); in larger
        exports, finished ones leave the window so each step stays cheap however many sequences there are.
        The shown clip is always included (its frames are read from the builder's clips)."""
        shown = self._preview_sequence() if self._preview_frames else None
        active = SequenceRef.of(shown) if shown is not None else None
        exported, _positions, done = self._proxy_export()
        if getattr(self, '_proxy_on_demand', False):
            clips = []  # built when viewed: only the shown clip, below
        elif len(exported) <= self.PROXY_WINDOW:
            clips = list(exported)
        else:
            cursor = self._proxy_cursor
            while cursor < len(exported) and exported[cursor][0] in done: cursor += 1
            self._proxy_cursor, clips = cursor, []
            for ref, sequence in exported[cursor:]:
                if ref not in done: clips.append((ref, sequence))
                if len(clips) >= self.PROXY_WINDOW: break
        if active is not None and all(ref != active for ref, _ in clips): clips.insert(0, (active, shown))
        return clips, active

    def _scrub_used(self, clips):
        """{ref: (first, last)} source frames each clip shows in the output; trimmed frames are cached last."""
        used = {}
        for ref, sequence in clips:
            try:
                timing = TimingMap(self.history.current.settings_for(ref), sequence.frame_count)
                used[ref] = (timing.settings.trim_start, timing.last_source)
            except ValueError:
                pass
        return used

    def _proxy_root(self) -> Path:
        """Persistent proxy media, beside (not inside) the disposable preview cache that Clear cache removes."""
        return self._preview_cache_root().with_name('proxies')

    def _proxy_settings(self):
        """(quality, disk budget): Automatic (0) is a quarter of the space above the reserves (plan §3.4)."""
        values = runtime_values()
        return values.get('proxy-quality', 'medium'), self.proxy_budget(values.get('proxy-disk-gib', 0))

    def proxy_budget(self, cap_gib=None) -> int:
        from .resources import disk_budgets
        if cap_gib is None: cap_gib = runtime_values().get('proxy-disk-gib', 0)
        if cap_gib > 0: return cap_gib * 1024**3
        manager = getattr(self, '_scrub_cache', None)
        folder = self._proxy_root()
        while not folder.exists() and folder != folder.parent: folder = folder.parent
        try: usage = shutil.disk_usage(folder)
        except OSError: return 0
        return disk_budgets(usage.free, usage.total, proxies_used=manager.disk_usage() if manager is not None else 0)[0]

    def performance_summary(self) -> dict:
        """Device policy, hardware and budgets for Preferences > Performance; probes, so off the GTK thread."""
        from . import hardware
        from .resources import scope_limit_path
        memory, budgets, gpus, _probe, policy = hardware.current(runtime_values().get('processing-backend', 'auto'))
        flatpak = os.path.exists('/.flatpak-info')
        if memory.contained:
            containment, detail = 'contained', (f'The kernel limits this app to {memory.cgroup_max / 2**30:.1f} GB '
                                                'with no swap.')
        elif not flatpak:
            containment, detail = (('contained', 'Each GPU job runs in its own memory-limited systemd scope.')
                                   if hardware.gpu_contained(memory) else
                                   ('unavailable', 'Your system does not offer per-app limits (no systemd user session).'))
        elif scope_limit_path(APP_ID).exists():
            containment, detail = 'pending', 'Installed; applies after you log out and back in.'
        else:
            containment, detail = 'installable', 'Not in force: GPU work stays on the CPU.'
        try: cpu = next(line.split(':', 1)[1].strip() for line in Path('/proc/cpuinfo').read_text().splitlines()
                        if line.startswith('model name'))
        except (OSError, StopIteration): cpu = 'CPU'
        return {'compute': policy.compute, 'present': policy.present, 'reasons': list(policy.reasons),
                'support': policy.support, 'cpu': f'{cpu} · {os.cpu_count() or 1} threads', 'ram_total': memory.total,
                'gpus': [{'name': g.name, 'vendor': g.vendor, 'vram_total': g.vram_total,
                          'drives_display': g.drives_display} for g in gpus],
                'budgets': {'ceiling': budgets.ceiling, 'reserve': budgets.reserve, 'frame_cache': budgets.frame_cache,
                            'worker_mib': budgets.worker_mib, 'contained': hardware.gpu_contained(memory)},
                'containment': containment, 'containment_detail': detail}

    def diagnose_report(self) -> str:
        from .cli import _diagnose
        return _diagnose()

    def enable_gpu_limit(self) -> str:
        from .resources import install_scope_limit
        path = str(install_scope_limit(APP_ID))
        home = str(Path.home())
        return '~' + path[len(home):] if path.startswith(home) else path

    def _scrub_cache_for(self, path):
        """The proxy store, synced with the export; None while proxies cannot be used (export, Deflicker view)."""
        sequence = self._preview_sequence() if self._preview_frames else None
        if self._choosing_sequences() or getattr(self, '_proxy_hold', False):
            # Choosing a folder and its sequences is browsing: nothing is built until the import is confirmed.
            # An opened project waits for the missing-proxy check (and the user's choice).
            manager = getattr(self, '_scrub_cache', None)
            if manager is not None: manager.pause()
            return None
        if (sequence is None or self._rendering or getattr(self, '_closed', False) or getattr(self, '_clearing_proxies', False)
                or path not in self._preview_frames or self._wants_exposure()):
            return None
        quality = self._proxy_settings()[0]
        manager = getattr(self, '_scrub_cache', None)
        if manager is None or manager.quality != QUALITY.get(quality, QUALITY['medium']):
            self._discard_scrub_cache()
            try:
                manager = ScrubManager(self._proxy_root(), quality=quality if quality in QUALITY else 'medium',
                                       runner_factory=playback_runner,
                                       disk_budget=lambda: self._proxy_settings()[1],
                                       on_ready=lambda done: GLib.idle_add(self._scrub_ready, done))
            except (OSError, ValueError):
                return None
            self._scrub_cache = manager
            self._proxy_done, self._proxy_cursor = set(), 0
            old = self._preview_cache_root() / 'scrub'  # temporary scrub windows from before proxy media
            if old.is_dir():
                threading.Thread(target=_remove_abandoned, args=(old,), name='scrub-cleanup', daemon=True).start()
        manager.set_clips(*self._scrub_clips())
        return manager

    def _resume_proxies(self):
        if not getattr(self, '_closed', False) and self._preview_frames:
            self._scrub_fill()
            if self._scrub_cache is not None and not self._scrub_cache.busy:
                self._start_still_preview()  # a still or thumbnail may come first; the builder follows from there
        return False

    def _choosing_sequences(self) -> bool:
        return hasattr(self, 'tabs') and self.tabs['Import'].get_active()

    def proxy_media_usage(self) -> int:
        try: return proxy_usage(self._proxy_root())
        except OSError: return 0

    def proxy_media_summary(self) -> tuple[int, int]:
        """(bytes, sequences) of stored proxies; a file walk, so callers run it off the GTK thread."""
        try: return proxy_summary(self._proxy_root())
        except OSError: return 0, 0

    def proxy_media_folder(self) -> Path:
        folder = self._proxy_root()
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def remove_unused_proxy_media(self) -> None:
        """Delete the proxies the open project's export does not use; its own (and any another instance holds) stay."""
        if self._rendering:
            self._toast("Wait for the export to finish before removing proxies."); return
        if getattr(self, '_clearing_proxies', False):
            return
        sequences = [sequence for _ref, sequence in self._proxy_export()[0]]
        quality, root = self._proxy_settings()[0], self._proxy_root()
        self._clearing_proxies = True
        def remove():
            try:
                freed = clear_proxies(root, keep=proxy_names(sequences, quality if quality in QUALITY else 'medium'))
            except OSError as error: message = f"Could not remove proxies: {error}"
            else: message = f"Removed {freed / 1024**3:.1f} GB of proxies the project does not use."
            GLib.idle_add(self._proxies_cleared, message)
        threading.Thread(target=remove, name='proxy-remove', daemon=True).start()

    def _check_proxies_on_open(self) -> None:
        """Off the GTK thread: which of the opened export's proxies are gone; then build, defer or ask."""
        exported = self._proxy_export()[0]
        if not exported:
            self._release_proxy_hold(); return
        refs, sequences = [ref for ref, _ in exported], [sequence for _, sequence in exported]
        quality, budget = self._proxy_settings()
        quality = quality if quality in QUALITY else 'medium'
        root, token = self._proxy_root(), object()
        self._proxy_check = token
        def check():
            try:
                coverage = proxy_coverage(root, sequences, quality)
                free = shutil.disk_usage(next(p for p in (root, *root.parents) if p.exists())).free
            except (OSError, StopIteration):
                coverage, free = None, None
            GLib.idle_add(self._proxies_checked, token, refs, coverage, free, budget)
        threading.Thread(target=check, name='proxy-check', daemon=True).start()

    def _proxies_checked(self, token, refs, coverage, free, budget):
        if token is not getattr(self, '_proxy_check', None) or getattr(self, '_closed', False):
            return False
        self._proxy_check = None
        if coverage is None or not coverage.missing:
            self._release_proxy_hold(); return False
        self._proxy_ready_refs = {refs[index] for index in coverage.ready}
        policy = runtime_values().get('proxy-on-open', 'ask')
        if policy in ('build', 'viewed'):
            self._apply_proxy_choice(policy)
            self._toast(f"Building proxies for {coverage.missing} sequence{'s' if coverage.missing > 1 else ''}." if policy == 'build'
                        else "Proxies are built as you view each sequence.")
            return False
        gib = proxy_size
        body = (f"Proxies are missing for {coverage.missing} of {coverage.total} sequences: {coverage.frames:,} frames, "
                f"about {gib(coverage.bytes)}. Proxies are viewer-sized copies for smooth scrubbing and playback; "
                "they take time to build once, then stay until removed.")
        if coverage.bytes > budget:
            body += (f"\n\nThis is more than the {gib(budget)} proxy budget: the last sequences will be built when "
                     "viewed. You can raise the budget in Preferences › Storage.")
        if free is not None and coverage.bytes > free:
            body += f"\n\nOnly {gib(free)} is free on the disk that holds them."
        dialog = Adw.AlertDialog(heading="Build proxies for this project?", body=body)
        dialog.add_response('viewed', "Build When Viewed")
        dialog.add_response('build', "Build Now")
        dialog.set_response_appearance('build', Adw.ResponseAppearance.SUGGESTED)
        dialog.set_default_response('build')
        dialog.set_close_response('viewed')  # closing builds the least: only what is opened
        remember = Gtk.CheckButton(label="Remember my choice", tooltip_text="Change it later in Preferences › Storage")
        dialog.set_extra_child(remember)
        dialog.connect('response', lambda _dialog, choice: self._proxy_choice_made(choice, remember.get_active()))
        self._proxy_dialog = dialog
        dialog.present(self)
        return False

    def _proxy_choice_made(self, choice, remember):
        self._proxy_dialog = None
        if remember:
            try: update_preferences({'proxy-on-open': choice}, settings=self.settings_store)
            except (OSError, ValueError, RuntimeError) as error: self._toast(f"Could not remember the choice: {error}")
        self._apply_proxy_choice(choice)

    def _apply_proxy_choice(self, choice):
        self._proxy_on_demand = choice == 'viewed'
        self._release_proxy_hold()

    def _release_proxy_hold(self):
        self._proxy_hold = False
        self._refresh_cache_views()
        GLib.idle_add(self._resume_proxies)

    def _build_all_proxies(self):
        self._proxy_on_demand = False
        self._refresh_cache_views()
        self._resume_proxies()

    def clear_proxy_media(self) -> None:
        if self._rendering:
            self._toast("Wait for the export to finish before clearing proxies."); return
        if getattr(self, '_clearing_proxies', False):
            return
        self.play_button.set_active(False)
        if hasattr(self, '_prefetched'): self._prefetched.clear()
        manager, self._scrub_cache = getattr(self, '_scrub_cache', None), None
        if manager is not None: manager.cancel()
        self._clearing_proxies = True  # _scrub_cache_for builds no new manager (which would lease folders again)
        if hasattr(self, 'cache_status'): self.cache_status.set_visible(False)
        def clear():
            try:
                if manager is not None: manager.close()  # waits for its build and releases its folder leases
                freed = clear_proxies(self._proxy_root())
            except OSError as error: message = f"Could not clear proxies: {error}"
            else: message = f"Cleared {freed / 1024**3:.1f} GB of proxies."
            GLib.idle_add(self._proxies_cleared, message)
        threading.Thread(target=clear, name='proxy-clear', daemon=True).start()

    def _proxies_cleared(self, message):
        self._clearing_proxies = False
        self._proxy_ready_refs = set()
        if hasattr(self, '_proxy_export_memo'): self._proxy_done = set()  # finished sequences may have been removed
        self._toast(message)
        dialog = getattr(self, '_preferences_window', None)
        if dialog is not None and hasattr(dialog, '_refresh_proxy_usage'): dialog._refresh_proxy_usage()  # after, not during
        self._start_still_preview()
        return False

    def _show_scrub_frame(self, path) -> bool:
        if self._preview_metadata is None:
            return False  # a clip's first frame loads normally, bringing its metadata (Lens reads it at once)
        manager = self._scrub_cache_for(path)
        clip = manager.clip(manager.active) if manager is not None else None
        index = clip.index_of(path) if clip is not None else None
        if index is None:
            return False
        prepared = getattr(self, '_prefetched', {}).pop((id(manager), manager.active, index), None)
        if prepared is not None:
            manager.focus(manager.active, index)
            pixbuf, texture, source_size = prepared
        else:
            try:
                hit = manager.frame(manager.active, index)
            except (OSError, ValueError):
                hit = None
            if hit is None:
                if manager.building(manager.active, index):
                    # Its window lands soon: hold the current frame rather than queue a still behind the build.
                    self._scrub_waiting = path
                    return True
                manager.want(manager.active, index)  # the still decodes now; this window is built next
                return False
            data, width, height, source_size = hit
            pixbuf, texture = _frame_images(data, width, height)
        self._scrub_waiting = None
        # The picture and its GPU texture share one buffer, so the viewer does not copy the frame again.
        self.preview_pixbuf, self._preview_texture, self._texture_pixbuf = pixbuf, texture, pixbuf
        self._preview_size = source_size
        self._prefetch_around(manager, index)
        # File size and metadata (Lens reads it on every page) come from the image thread, never the main one.
        generation = self._still_generation
        if not self._playing:  # playing keeps the clip's metadata rather than reading every file
            try:
                self._submit_image_work(self._scrub_metadata_worker, generation, path)
            except RuntimeError:
                pass
        if getattr(self, '_light_done', None) is None:
            GLib.idle_add(self._scrub_frame_shown, generation)  # a full update is not already on its way
        else:
            self._schedule_full_preview()
        return True

    def _prefetch_around(self, manager, index):
        """Prepare the next scrub steps (two ahead, one behind) on a background thread."""
        clip = manager.clip(manager.active)
        previous = getattr(self, '_scrub_last', (None, index))
        direction = 1 if previous[0] != manager.active or index >= previous[1] else -1
        self._scrub_last = (manager.active, index)
        prefetched = self._prefetched = getattr(self, '_prefetched', OrderedDict())
        wanted = ([index + 1, index + 2, index + 3, index + 4] if self._playing
                  else [index + direction, index + 2 * direction, index - direction])
        keys = [(id(manager), manager.active, i) for i in wanted
                if 0 <= i < clip.sequence.frame_count and clip.cached(i)]
        keys = [key for key in keys if key not in prefetched and key not in getattr(self, '_prefetching', set())]
        if not keys:
            return
        if getattr(self, '_prefetch_executor', None) is None:
            self._prefetch_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scrub-prefetch")
        self._prefetching = getattr(self, '_prefetching', set()) | set(keys)
        def work():
            for key in keys:
                try:
                    hit = manager.peek(key[1], key[2])
                    result = (*_frame_images(*hit[:3]), hit[3]) if hit is not None else None
                except (OSError, ValueError):
                    result = None
                GLib.idle_add(self._prefetched_frame, manager, key, result)
        try:
            self._prefetch_executor.submit(work)
        except RuntimeError:
            self._prefetching -= set(keys)

    def _prefetched_frame(self, manager, key, result):
        self._prefetching.discard(key)
        if result is not None and manager is getattr(self, '_scrub_cache', None) and not getattr(self, '_closed', False):
            self._prefetched[key] = result
            while len(self._prefetched) > 8:  # about 18 MB at 1148 px
                self._prefetched.popitem(last=False)
        return False

    def _scrub_metadata_worker(self, generation, path):
        try:
            file_bytes, metadata = path.stat().st_size, inspect_file(path)
        except (OSError, ValueError, RuntimeError):
            file_bytes = metadata = None
        GLib.idle_add(self._scrub_metadata_done, generation, path, file_bytes, metadata)

    def _scrub_metadata_done(self, generation, path, file_bytes, metadata):
        if generation == self._still_generation and path == self._preview_path and not getattr(self, '_closed', False):
            self._preview_file_bytes, self._preview_metadata = file_bytes, metadata
            self._show_metadata(metadata)
            if self.tabs['Sequences'].get_active(): self._update_preview()
        return False

    def _scrub_frame_shown(self, generation):
        if generation == self._still_generation and not getattr(self, '_closed', False):
            self.deflicker_editor.sync_region()
            self._update_preview()
            self._refresh_control_sensitivity()
        return False

    def _scrub_ready(self, manager):
        if manager is getattr(self, '_scrub_cache', None) and not getattr(self, '_closed', False):
            self._schedule_fill(50)  # first: the builder drives itself even if a view update below fails
            manager._collect()
            exported, _positions, done = self._proxy_export()
            if len(exported) > self.PROXY_WINDOW:  # finished sequences leave the rolling window
                done.update(ref for ref, clip in manager.clips.items() if clip.directory is not None and not clip.missing())
            # A window arrived: show the frame that waited for it, or decode it if the build was cancelled.
            waiting, self._scrub_waiting = getattr(self, '_scrub_waiting', None), None
            clip = manager.clip(manager.active)
            if waiting is not None and waiting == self._preview_path and not self._playing and clip is not None:
                index = clip.index_of(waiting)
                if not (index is not None and clip.cached(index) and self._show_scrub_frame(waiting)):
                    self._still_pending = (self._still_generation, waiting)
            elif self._still_pending is not None and self._still_runner is None and clip is not None:
                generation, path = self._still_pending
                index = clip.index_of(path)
                if index is not None and clip.cached(index):
                    self._still_pending = None
                    self._show_scrub_frame(path)
            self._refresh_cache_views()
            if getattr(self, '_trim_state', None) is not None: self._trim_view_update(getattr(self, '_trim_settings', None))
            else: self._start_still_preview()
        return False

    def _schedule_fill(self, delay=250):
        """Ask for the builder's next job soon (once; _scrub_fill defers to other work and asks again)."""
        if getattr(self, '_fill_retry', None) or getattr(self, '_closed', False):
            return
        def run():
            self._fill_retry = None
            self._scrub_fill()
            return False
        self._fill_retry = GLib.timeout_add(delay, run)

    def _scrub_fill(self) -> None:
        # The plan and the export follow the viewers and the project, so re-check them when idle.
        path = self._preview_path
        manager = self._scrub_cache_for(path) if path is not None else getattr(self, '_scrub_cache', None)
        if (manager is None or self._rendering or (self._playing and not getattr(self, '_proxy_play', False))
                or self._still_pending is not None
                or getattr(self, '_playback_pending', None) is not None or getattr(self, '_closed', False)
                or getattr(self, '_detail_runner', None) or getattr(self, '_detail_timeout', None)):
            self._refresh_cache_views()  # detail tiles, playback and stills come first
            if manager is not None and not manager.complete and not self._rendering:
                self._schedule_fill()  # not every path that defers the builder wakes it again: check back
            return
        clips, active = self._scrub_clips()
        manager.set_clips(clips, active, self._scrub_used(clips))
        manager.resume()
        manager.fill()
        self._refresh_cache_views()

    def _scrub_cached_clip(self, ref):
        """The cached windows of a clip, for the timeline and filmstrip bars (None: nothing to show)."""
        manager = getattr(self, '_scrub_cache', None)
        return manager.clip(ref) if manager is not None else None

    def _refresh_cache_views(self):
        """Proxy building shows only while it runs (status bar label and bar, cached ranges, card and row badges)."""
        manager = getattr(self, '_scrub_cache', None)
        if hasattr(self, 'cache_status'):
            # The builder's own clips: the rolling window may already name sequences it has not been given yet.
            refs = [ref for ref, _ in self._scrub_clips()[0] if manager.clip(ref) is not None] \
                if manager is not None and self._preview_frames else []
            queue = manager.queue() if refs else []
            states = [manager.status(ref, queue) for ref in refs]
            over = sum(state.state == 'over_budget' for state in states)
            running = manager is not None and not manager.complete and not manager.paused and not self._rendering
            on_demand = getattr(self, '_proxy_on_demand', False) and not self._choosing_sequences()
            rendering = None if running or over or on_demand or self._rendering else self._render_activity()
            self.cache_status.set_visible(running or bool(over) or on_demand or rendering is not None)
            self.cache_bar.set_visible(running or rendering is not None)
            if rendering is not None:
                self.cache_label.set_label(rendering[0]); self.cache_bar.set_fraction(rendering[1])
                self.cache_status.set_tooltip_text(rendering[2])
            self.proxy_build_all.set_visible(on_demand)
            if running:
                done, total = manager.progress()
                exported, _positions, finished = self._proxy_export()
                ready = sum(state.state == 'cached' for ref, state in zip(refs, states) if ref not in finished)
                ready += len(finished)
                if len(exported) > self.PROXY_WINDOW:
                    done, total = ready, len(exported)  # sequences, not frames, across a rolling window
                now = next((ref for ref, state in zip(refs, states) if state.state == 'caching'), None)
                index = self._sequence_indices.get(now) if now is not None else None
                current = (f' · now {self.sequences[index].frames[0].stem}' if index is not None else '')
                self.cache_label.set_label(f'Building proxies{current} · {ready} of {max(len(states), len(exported))} ready')
                self.cache_status.set_tooltip_text('Proxies are built one sequence at a time: the one on screen first, '
                                                   'then the others in review order. You can keep working.')
                self.cache_bar.set_fraction(done / total if total else 0)
            elif over:
                self.cache_label.set_label(f'{over} sequence{"s" if over > 1 else ""} not cached: proxy disk budget full '
                                           '(built when viewed)')
            elif on_demand:
                self.cache_label.set_label('Proxies built when viewed')
                self.cache_status.set_tooltip_text('Only the sequence on screen gets a proxy. Build all builds the rest '
                                                   'one at a time while you keep working.')
            # Tools whose look appears only once frames are built say so in their own row too (the status bar is
            # easy to miss on a large screen).
            busy = self.cache_status.get_visible() and self.cache_bar.get_visible()
            for kind, editor in getattr(self, 'cleanup_editors', {}).items():
                if kind == 'stabilize' and getattr(self, '_stabilize_runner', None): continue  # its analysis bar wins
                if kind == 'color_drift' and self._colour_analysis() is not None:
                    editor.set_progress(*self._colour_analysis()); continue
                on = busy and editor.settings is not None and getattr(editor.settings, editor.ENABLE)
                editor.set_progress(self.cache_bar.get_fraction() if on else None, self.cache_label.get_label())
        finished = getattr(self, '_finished_cache', None)
        version = (id(manager), manager.version if manager is not None else 0,
                   id(finished), finished.version if finished is not None else 0,
                   id(getattr(self, '_finished_memo', None)))   # a new recipe turns the shown clip amber
        if version != getattr(self, '_cache_drawn', None):  # cache bars change only when windows do
            self._cache_drawn = version
            if hasattr(self, 'timeline_editor'): self.timeline_editor.area.queue_draw()
            if hasattr(self, 'filmstrip'): self.filmstrip.queue_draw()
        self._refresh_proxy_badges()

    _PROXY_BADGES = {'cached': ('Proxy ready', 'proxy-ready'), 'caching': ('Caching {pct}', 'proxy-caching'),
                     'queued': ('Queued #{pos}{part}', 'proxy-queued'), 'pending': ('Checking files', 'proxy-queued'),
                     'over_budget': ('No space · budget full', 'proxy-over'), 'failed': ('Proxy failed', 'proxy-over')}
    _PROXY_TIPS = {'cached': 'Proxy ready: scrubs and plays smoothly',
                   'caching': 'Building this proxy now (one sequence at a time)',
                   'queued': 'Waiting for the proxies ahead of it; built in review order',
                   'pending': 'Checking the photos before building its proxy',
                   'over_budget': 'Not cached: the proxy disk budget is full. It is built when you view it; '
                                  'raise the budget in Preferences › Proxy media',
                   'failed': 'The proxy could not be built; playback reads the photos instead',
                   'viewed': 'No proxy yet: it is built when you open this sequence (or use Build all in the status bar)'}

    def _proxy_badge(self, ref):
        """(text, css class) for a sequence's proxy state, or None when it is not part of the proxy set."""
        manager = getattr(self, '_scrub_cache', None)
        if manager is None or self._choosing_sequences():
            return None
        if manager.clip(ref) is None:  # outside the rolling window of a large export, or not viewed yet
            _exported, positions, done = self._proxy_export()
            if ref in done or ref in getattr(self, '_proxy_ready_refs', ()):
                return self._PROXY_BADGES['cached'][0], 'proxy-ready', self._PROXY_TIPS['cached'], 'cached'
            if ref in positions and getattr(self, '_proxy_on_demand', False):
                return 'Built when viewed', None, self._PROXY_TIPS['viewed'], 'viewed'
            if ref in positions:
                position = positions[ref] - self._proxy_cursor + 1
                return f'Queued #{position}', 'proxy-queued', self._PROXY_TIPS['queued'], 'queued'
            return None
        status = manager.status(ref, getattr(self, '_proxy_queue', None))
        text, css = self._PROXY_BADGES.get(status.state, (None, None))
        if text is None:
            return None
        part = f' · {status.done / status.total:.0%}' if status.done and status.total else ''
        return (text.format(pct=f'{status.done / status.total:.0%}' if status.total else '', pos=status.position, part=part),
                css, self._PROXY_TIPS[status.state], status.state)

    def _refresh_proxy_badges(self):
        manager = getattr(self, '_scrub_cache', None)
        self._proxy_queue = manager.queue() if manager is not None else None  # one queue for every badge below
        try: self._refresh_badges_now()
        finally: self._proxy_queue = None

    def _refresh_badges_now(self):
        for item in list(getattr(self, '_bound_order_items', ())):
            if item.get_item() is not None and hasattr(item, 'proxy_badge'):
                self._set_proxy_badge(item.proxy_badge, item.get_item().ref, item.get_child())
        for item in list(getattr(self, '_bound_cards', ())):
            if item.get_item() is not None and getattr(item, 'proxy_badge', None) is not None:
                self._set_proxy_badge(item.proxy_badge, item.get_item().ref, item.get_child())

    _PROXY_CLASSES = ('proxy-ready', 'proxy-caching', 'proxy-queued', 'proxy-over')

    def _set_proxy_badge(self, label, ref, card=None):
        """The badge text plus the state colour on the badge and on its card or row (green, yellow, red)."""
        badge = self._proxy_badge(ref)
        label.set_visible(badge is not None)
        for widget in (label, card):
            if widget is None: continue
            for css in self._PROXY_CLASSES: widget.remove_css_class(css)
            if badge is not None and badge[1]: widget.add_css_class(badge[1])
        if badge is not None:
            label.set_label(badge[0]); label.set_tooltip_text(badge[2])

    # --- Finished frames: the Output viewer's edit stack rendered natively into cached windows ----------------
    def _finished_frame(self, display):
        """The Output viewer's finished texture for ``display`` settings at the playhead, or None (draw the mesh).

        Windows of 24 frames are rendered in the background at viewer size, keyed by the settings that change
        pixels, so scrubbing shows the export's look without per-frame work; a miss asks for that window next."""
        target = self._finished_target(display)
        if target is None:
            from .native import denoise_active
            memo = getattr(self, '_finished_memo', None)
            pending = memo is not None and getattr(self, '_finished_pending', None) == memo[0]
            self._render_note('Preparing effects…' if pending else
                              'Denoise shows on export only' if denoise_active(display) else None)
            return None
        manager, ref, index, key = target
        shown = getattr(self, '_finished_shown', None)
        if shown is not None and shown[0] == (key, index):
            self._render_note(None)
            return shown[1]
        ram = _FINISHED_RAM.frames
        if (key, index) in ram:   # a recently visited frame: no decode, only a texture over its pixels
            ram.move_to_end((key, index))
            pixbuf = ram[(key, index)]
            texture = Gdk.MemoryTexture.new(pixbuf.get_width(), pixbuf.get_height(), Gdk.MemoryFormat.R8G8B8,
                                            pixbuf.read_pixel_bytes(), pixbuf.get_rowstride())
            self._finished_shown = ((key, index), texture, pixbuf)
            self._render_note(None)
            return texture
        try:
            hit = manager.frame(ref, index)
        except (OSError, ValueError):
            hit = None
        if hit is None:
            manager.want(ref, index)
            self._finished_fill()
            blocked = getattr(self, '_finished_blocked', None)
            self._render_note(f'Effects paused · {self.BACKGROUND_PAUSES[blocked]}' if blocked else 'Rendering effects…')
            return None
        self._render_note(None)
        pixbuf, texture = _frame_images(*hit[:3])
        self._finished_shown = ((key, index), texture, pixbuf)   # the texture shares the pixbuf's buffer
        self._remember_finished((key, index), pixbuf)
        return texture

    def _remember_finished(self, slot, pixbuf):
        """Keep decoded finished frames the user visits, within the machine's frame-cache ceiling (plan §3.4);
        the whole cache is released after three idle minutes. Pixels only, never textures: GTK keeps a texture's
        GPU copy for as long as the texture lives, and a few hundred of them stalled its renderer for seconds."""
        cache = _FINISHED_RAM   # one per process: windows share it, so a frame is never held twice
        if cache.cap is None:
            from .resources import budgets, read_memory
            try: cache.cap = budgets(read_memory()).frame_cache
            except OSError: cache.cap = 256 * 1024**2
        if slot in cache.frames:
            return
        cache.frames[slot] = pixbuf
        cache.bytes += pixbuf.get_byte_length()
        while cache.bytes > cache.cap and len(cache.frames) > 1:
            cache.bytes -= cache.frames.popitem(last=False)[1].get_byte_length()
        if getattr(self, '_finished_ram_timer', None): GLib.source_remove(self._finished_ram_timer)
        self._finished_ram_timer = GLib.timeout_add_seconds(180, self._release_finished_ram)

    def _release_finished_ram(self):
        self._finished_ram_timer = None
        _FINISHED_RAM.frames.clear(); _FINISHED_RAM.bytes = 0
        return False

    def _render_note(self, text):
        """Show or hide the Output header's render note; called while drawing, so the label changes on idle."""
        if text == getattr(self, '_render_note_text', None) or not hasattr(self, 'output_render_note'):
            return
        self._render_note_text = text
        def apply():
            if getattr(self, '_render_note_text', None) == text and not getattr(self, '_closed', False):
                self.output_render_note.set_label(text or '')
                self.output_render_note.set_visible(text is not None)
                self.output_render_note.set_tooltip_text(
                    'Output shows these effects once their frames have rendered in the background; until then it '
                    'shows a quick approximation.' if text and 'Denoise' not in text else
                    'Denoise combines neighbouring frames and is applied when you export.' if text else None)
            return False
        GLib.idle_add(apply)

    def _finished_target(self, display):
        """(manager, ref, trimmed index, recipe key) for the shown frame; builds the manager and recipe on demand."""
        if (not self._preview_frames or self._rendering or getattr(self, '_closed', False)
                or getattr(self, '_finished_failed', False)):
            return None
        sequence = self._preview_sequence()
        source = self._source_preview_index(self._preview_index)
        if sequence is None or source is None:
            return None
        stabilize = getattr(self, '_stabilize_session', None)
        ready = getattr(self, '_stabilize_ready', None)
        if not (display.stabilize_enabled and ready is not None and ready == getattr(self, '_stabilize_key', None)):
            stabilize, display = None, replace(display, stabilize_enabled=False)
        exposure = self.deflicker_editor.session if getattr(self.deflicker_editor, 'ready', False) else None
        if exposure is None:  # shown once its analysis is ready, as the Timing page does
            display = replace(display, deflicker_enabled=False, ramp_enabled=False, color_drift_enabled=False)
        memo = (display, id(sequence), sequence.frame_count, ready if stabilize else None,
                (id(exposure), exposure.curve_key) if exposure is not None else None)
        if memo != (getattr(self, '_finished_memo', None) or (None,))[0]:
            # The recipe reads photo headers and copies analysis files: never on the GTK thread.
            from .engine import trimmed_sequence
            from .native import finished_window_recipe
            trimmed, ref, files = trimmed_sequence(sequence, display), SequenceRef.of(sequence), self.render_cache_folder() / 'recipes'
            self._finished_memo, self._finished_pending = (memo, trimmed, None), memo
            def work():
                try:
                    made = finished_window_recipe(trimmed, display, exposure=exposure, stabilize=stabilize, files=files)
                except (OSError, ValueError, RuntimeError):
                    made = None
                GLib.idle_add(self._finished_recipe_done, memo, ref, trimmed, made)
            if getattr(self, '_finished_executor', None) is None:
                self._finished_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='finished-recipe')
            try: self._finished_executor.submit(work)
            except RuntimeError: pass
        _memo, trimmed, recipe = self._finished_memo
        manager = getattr(self, '_finished_cache', None)
        index = source - display.trim_start
        if recipe is None or manager is None or not 0 <= index < trimmed.frame_count:
            return None
        return manager, SequenceRef.of(sequence), index, recipe.key

    def _finished_recipe_done(self, memo, ref, trimmed, made):
        current = getattr(self, '_finished_memo', None)
        if current is None or current[0] != memo or getattr(self, '_closed', False):
            return False
        self._finished_pending = None
        if made is None:
            return False
        recipe = Recipe(*made, fallback=getattr(made[2], 'fallback', None))
        self._finished_memo = (memo, trimmed, recipe)
        manager = self._finished_manager()
        if manager is not None:
            manager.set_clips([(ref, trimmed)], ref, recipes={ref: recipe})
            self._finished_fill()
            if hasattr(self, 'output_area'): self.output_area.queue_draw()
        self._refresh_cache_views()
        return False

    def _finished_manager(self):
        manager = getattr(self, '_finished_cache', None)
        if manager is None:
            try:
                manager = self._finished_cache = ScrubManager(
                    # One worker per window: the retained preview worker accepts no geometry.
                    self.render_cache_folder(), quality='high', runner_factory=BackgroundRunner,
                    disk_budget=lambda: render_budget(self.render_cache_folder(), manager.disk_usage(),
                                                      runtime_values().get('render-cache-gib', 0)),
                    on_ready=lambda done: GLib.idle_add(self._finished_ready, manager))
            except (OSError, ValueError):
                self._finished_failed = True
                return None
        return manager

    BACKGROUND_PAUSES = {'battery': 'on battery', 'memory': 'memory is short'}

    def _background_blocked(self):
        """Why background rendering waits ('battery', 'memory') or None; rechecked at most every 2 s."""
        import time
        now = time.monotonic()
        checked = getattr(self, '_background_checked', None)
        if checked is not None and now - checked[0] < 2:
            return checked[1]
        from .resources import GIB, admit, budgets, on_battery, read_memory, under_pressure
        reason = None
        if on_battery() and not runtime_values().get('render-on-battery', False):
            reason = 'battery'
        else:
            try:
                memory = read_memory()
                # shortcut: a window worker's peak is estimated as 0.5 GiB (24-bit 4.6K sources); measure per plan later.
                if under_pressure(memory) or not admit(memory, GIB // 2, budgets(memory)):
                    reason = 'memory'
                    self._release_finished_ram()   # the RAM cache shrinks first
            except OSError:
                pass
        self._background_checked = (now, reason)
        return reason

    def _finished_fill(self):
        """Render the next finished window unless stills, playback or export need the decoder, or the machine
        asks background work to wait (on battery, memory short)."""
        manager = getattr(self, '_finished_cache', None)
        if manager is None or getattr(self, '_closed', False):
            return
        blocked = None if self._rendering else self._background_blocked()
        if blocked != getattr(self, '_finished_blocked', None):
            self._finished_blocked = blocked
            self._refresh_cache_views()
        if blocked is not None:
            manager.pause()
            if not getattr(self, '_finished_retry', None):
                def again():
                    self._finished_retry = None
                    self._finished_fill()
                    return False
                self._finished_retry = GLib.timeout_add_seconds(5, again)
            return
        if self._rendering or self._playing or self._still_pending is not None:
            manager.pause()
            if not self._rendering and not getattr(self, '_finished_retry', None):
                def retry():
                    self._finished_retry = None
                    self._finished_fill()
                    return False
                self._finished_retry = GLib.timeout_add(300, retry)
            return
        manager.resume()
        manager.fill()

    def _finished_ready(self, manager):
        if manager is getattr(self, '_finished_cache', None) and not getattr(self, '_closed', False):
            self._finished_shown = None   # a window landed: the playhead's frame may be in it
            if hasattr(self, 'output_area'): self.output_area.queue_draw()
            self._finished_fill()
            self._refresh_cache_views()
        return False

    def _render_states(self, ref):
        """Per-frame render state of a clip for the timeline bar (0 no proxy, 1 proxy without its effects, 2 ready).

        Effects are rendered for the shown clip at the stage on screen; other clips show their proxies."""
        proxies = getattr(self, '_scrub_cache', None)
        clip = proxies.clip(ref) if proxies is not None else None
        finished = getattr(self, '_finished_cache', None)
        memo = getattr(self, '_finished_memo', None)
        recipe = memo[2] if memo is not None else None
        pending = memo is not None and getattr(self, '_finished_pending', None) == memo[0]
        shown = self._preview_frames and self._preview_sequence() is not None \
            and SequenceRef.of(self._preview_sequence()) == ref
        effects = finished.clip(ref) if shown and recipe is not None and finished is not None else None
        waiting = shown and (pending or (recipe is not None and effects is None))
        if clip is None and effects is None and not waiting:
            return None
        trim = memo[0][0].trim_start if memo is not None else 0
        def state(index):
            proxy = clip is not None and clip.cached(index)
            if effects is not None:
                local = index - trim
                return 2 if 0 <= local < effects.sequence.frame_count and effects.cached(local) else int(proxy)
            return 1 if waiting and proxy else 2 * proxy
        version = (id(proxies), getattr(proxies, 'version', 0), id(finished), getattr(finished, 'version', 0),
                   recipe.key if recipe is not None else None, waiting)
        return SimpleNamespace(version=version, state=state)

    def _render_activity(self):
        """(label, fraction, tooltip) while effects are rendering for the shown clip, else None."""
        finished = getattr(self, '_finished_cache', None)
        memo = getattr(self, '_finished_memo', None)
        blocked = getattr(self, '_finished_blocked', None)
        if finished is None or memo is None or memo[2] is None or finished.complete or (finished.paused and not blocked):
            return None
        done, total = finished.progress()
        if blocked and total and done < total:
            return (f'Rendering effects paused · {self.BACKGROUND_PAUSES[blocked]} · {done} of {total} frames',
                    done / total,
                    'Plug in, or allow rendering on battery in Preferences › Performance.' if blocked == 'battery' else
                    'Other applications need the memory; rendering resumes by itself.')
        if not total or done >= total:
            return None
        used = finished.disk_usage()
        return (f'Rendering effects · {done} of {total} frames · {used / 2**30:.1f} GB',
                done / total,
                'Effects render in the background, nearest the playhead first, so scrubbing shows the finished look. '
                'They pause for playback and export and are kept until the edit changes.')

    def render_cache_folder(self) -> Path:
        # Beside the preview cache, like proxies: its own budget, and Preferences' "Clear cache" leaves it alone.
        return self._preview_cache_root().with_name('renders')

    def render_cache_summary(self) -> tuple[int, int]:
        """(bytes used, effective budget) of rendered effects; a file walk, so callers run it off the GTK thread."""
        try: used = proxy_summary(self.render_cache_folder())[0]
        except OSError: used = 0
        return used, render_budget(self.render_cache_folder(), used, runtime_values().get('render-cache-gib', 0))

    def clear_render_cache(self) -> None:
        """Remove every rendered effects frame; they render again in the background when needed."""
        if self._rendering:
            self._toast("Wait for the export to finish before clearing rendered effects."); return
        cache, self._finished_cache = getattr(self, '_finished_cache', None), None
        self._finished_memo = self._finished_shown = None
        self._release_finished_ram()
        if cache is not None: cache.cancel()
        def clear():   # after the manager lets go of its folders; file removal stays off the GTK thread
            if cache is not None: cache.close()
            try: clear_proxies(self.render_cache_folder())
            except OSError: pass
            shutil.rmtree(self.render_cache_folder() / 'recipes', ignore_errors=True)
            GLib.idle_add(self._render_cache_cleared)
        threading.Thread(target=clear, name='render-cache-clear', daemon=True).start()

    def _render_cache_cleared(self):
        if not getattr(self, '_closed', False):
            if hasattr(self, 'output_area'): self.output_area.queue_draw()
            self._refresh_cache_views()
        return False

    def _discard_finished_cache(self):
        cache, self._finished_cache = getattr(self, '_finished_cache', None), None
        self._finished_memo = self._finished_shown = None
        if getattr(self, '_finished_ram_timer', None): GLib.source_remove(self._finished_ram_timer)
        self._release_finished_ram()
        if cache is not None:
            cache.cancel()
            threading.Thread(target=cache.close, name='finished-close', daemon=True).start()

    def _discard_scrub_cache(self) -> None:
        self._discard_finished_cache()
        if hasattr(self, '_prefetched'): self._prefetched.clear()
        cache, self._scrub_cache = getattr(self, '_scrub_cache', None), None
        if cache is None:
            return
        cache.cancel()
        self._scrub_waiting = None
        if hasattr(self, 'cache_status'): self.cache_status.set_visible(False)
        if not getattr(self, '_closed', False):
            def close():
                try: cache.close()
                finally: GLib.idle_add(self._scrub_closed)
            self._scrub_closing = getattr(self, '_scrub_closing', 0) + 1
            try:  # a cancelled window finishes off the main thread; export waits for it; closing the window waits too
                threading.Thread(target=close, name='scrub-close', daemon=True).start()
                return
            except RuntimeError:
                self._scrub_closing -= 1
        cache.close()

    def _scrub_closed(self):
        self._scrub_closing -= 1
        return False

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
        runner = self._still_runner = StillRunner()   # the shared worker keeps the renderer and VA-API device open
        try:
            self._submit_image_work(self._still_preview_worker, generation, path, runner, self._current_exposure(),
                                    self._still_sizing(path))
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

    def _load_still(self, path: Path, runner: FFmpegRunner, max_size: int, exposure=None, *, decode_scale=1, playback=True):
        pixbuf = size = error = None
        try:
            cache = getattr(self, '_playback_cache', None)
            index = cache.index_of(path) if cache is not None and playback and getattr(cache, "exposure", None) is exposure else None
            if index is not None:
                data = GLib.Bytes.new(cache.read(index))
                pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(data, GdkPixbuf.Colorspace.RGB, False, 8,
                                                       cache.width, cache.height, cache.width * 3)
                return pixbuf, cache.source_size, None
            folder = self._preview_cache_root() / "stills"
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="still-", dir=folder) as temporary:
                output = Path(temporary) / "frame.ptmcache"
                logs = []
                command = still_preview_command(path, output, max_size, display=True,
                                                **({'decode_scale': decode_scale} if decode_scale != 1 else {}))
                spots = getattr(self, '_still_spots', ())   # immutable tuple set on the GTK thread
                if spots and path in self._preview_frames:
                    command += ['--spots', ';'.join(f'{x!r},{y!r},{r!r}' for x, y, r in spots)]
                if exposure is not None:
                    offset = exposure.index_of(path)
                    if offset is None: raise ValueError("Frame is outside the exposure analysis")
                    command = with_exposure(command, exposure.curve, start=offset)
                with DECODE_LOCK:
                    code = runner.run(command, on_log=logs.append)
                if code:
                    lines = "\n".join(logs).splitlines()
                    raise ValueError(lines[-1][-400:] if lines else "Preview cancelled")
                data, width, height, size = read_still(output, max_size)   # size: the full stored source raster
                pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(data), GdkPixbuf.Colorspace.RGB, False, 8,
                                                         width, height, width * 3)
        except Exception as failure:
            error = str(failure)
            if decode_scale != 1 and not runner._cancelled.is_set():
                # Some JPEGs (lossless, odd sampling) refuse reduced decoding: fall back to a full decode.
                return self._load_still(path, runner, max_size, exposure, decode_scale=1, playback=playback)
        return pixbuf, size, error

    def _still_preview_worker(self, generation: int, path: Path, runner: FFmpegRunner, exposure=None, sizing=(1280, 1)) -> None:
        max_size, scale = sizing
        result = self._load_still(path, runner, max_size, exposure, decode_scale=scale)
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
        self._discard_scrub_cache()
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

    def _get_thumbnail(self, area, path: Path, *, tooltip=True):
        if not self._thumbnail_visible(area):
            return None
        if path in self._thumbnail_cache:
            self._thumbnail_cache.move_to_end(path)
            pixbuf, error = self._thumbnail_cache[path]
            if tooltip: area.set_tooltip_text(f"Preview unavailable: {error}" if error else None)
            return pixbuf
        if tooltip: area.set_tooltip_text("Loading preview…")
        if self._thumbnail_active and self._thumbnail_active[:2] == (self._thumbnail_generation, path):
            self._thumbnail_active[2].add(area)
        else:
            self._thumbnail_pending.setdefault(path, set()).add(area)
        self._start_still_preview()
        return None

    def _start_thumbnail(self) -> None:
        if getattr(self, '_playing', False):
            return
        if not self._thumbnail_pending:
            self._scrub_fill()
            return
        while self._thumbnail_pending:
            path, areas = self._thumbnail_pending.popitem(last=False)
            areas = {area for area in areas if self._thumbnail_visible(area)}
            if not areas:
                continue
            generation = self._thumbnail_generation
            self._thumbnail_active = (generation, path, areas)
            runner = self._still_runner = StillRunner()
            args = (generation, self._still_generation, path, areas, runner)
            try:
                self._submit_image_work(self._thumbnail_worker, *args)
            except RuntimeError as error:
                # Finish on the next GTK iteration so a failed thread cannot recurse through the queue.
                GLib.idle_add(self._thumbnail_done, *args[:-1], None, str(error))
            return

    def _thumbnail_worker(self, generation, still_generation, path, areas, runner) -> None:
        try:  # header only: thumbnails decode JPEGs at the smallest scale that still covers 220 px
            _, width, height = GdkPixbuf.Pixbuf.get_file_info(str(path))
            scale = thumbnail_scale((width, height), 220) if width and height else 1
        except (GLib.Error, TypeError):
            scale = 1
        pixbuf, _, error = self._load_still(path, runner, 220, decode_scale=scale, playback=False)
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
        from .native import exposure_correcting
        return (self.tabs['Timing'].get_active() and not self.trim_tool.get_active()
                and exposure_correcting(self._settings())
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
            ctx.set_source_rgb(*palette.PANEL_2)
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
        cache = self._scrub_cached_clip(SequenceRef.of(sequence))
        if cache is not None:  # cache bar along the bottom: green where scrubbing reads cached frames
            count = self._preview_count()
            ctx.set_source_rgb(*palette.LINE); ctx.rectangle(0, height - 2, width, 2); ctx.fill()
            ctx.set_source_rgb(*palette.SUCCESS)
            for px in range(0, width, 2):
                local = min(count - 1, int(px / max(1, width) * count))
                if cache.cached(self._source_preview_index(local)): ctx.rectangle(px, height - 2, 2, 2)
            ctx.fill()
        ctx.set_source_rgb(*palette.PLAYHEAD)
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
        memo = getattr(self, '_bounds_memo', None)
        if memo is not None and getattr(self, '_frozen_settings', None) is not None:
            if area not in memo: memo[area] = self._viewer_bounds_now(area)  # once per viewer per scrub step
            return memo[area]
        return self._viewer_bounds_now(area)

    def _viewer_bounds_now(self, area):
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
        scrub = getattr(self, '_scrub_cache', None)
        if scrub is not None and scrub._runner is not None: scrub._runner.cancel()  # retried later; tiles come first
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
        if hasattr(self, 'transform_editor') and not self._playing and self.tabs['Framing'].get_active():
            self._sync_transform_editor()   # not per playback frame: playback stays cheap
        if hasattr(getattr(self, 'deflicker_editor', None), 'update_playhead'):
            self.deflicker_editor.update_playhead(self._source_preview_index(self._preview_index))
        if hasattr(self, 'ramp_editor'):   # cheap: redraws only when the frame changes, so a hidden graph is current when shown
            source = self._source_preview_index(self._preview_index)
            self.ramp_editor.set_playhead(None if source is None else source - self._trim_start)
            self.cleanup_editors['color_drift'].set_playhead(None if source is None else source - self._trim_start)
        if hasattr(self, 'stabilize_graph'):   # cheap: redraws only when the frame changes
            source = self._source_preview_index(self._preview_index)
            self.stabilize_graph.set_playhead(None if source is None else source - self._trim_start)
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
        return (settings.crop_enabled or settings.straighten_enabled or settings.transform_enabled or settings.pan_zoom_enabled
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
            try:
                validate_straighten(self._settings(), self._preview_size)
                geometry_matrix(self._settings(), self._preview_size, self._playhead_piece()[0])   # Transform too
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
        for name in ('pan_zoom_editor', 'warp_editor', 'lens_editor'):  # Level has no typed fields left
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
        self._update_viewer_cursor()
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

    # --- Spots and Stabilize on the Source viewer (docs/CLEANUP_TOOLS.md) ---------------------------------
    def _cleanup_viewer_tool(self):
        tool = self.framing_tool.get_active_id() if self.tabs['Framing'].get_active() else None
        return tool if tool in ('spots', 'stabilize') and self.preview_pixbuf is not None else None

    def _source_pixel(self, wx, wy):
        x, y, scale = getattr(self, '_source_map', (0, 0, 0))
        return ((wx - x) / scale, (wy - y) / scale, scale) if scale > 0 else None

    def _spot_at(self, px, py, scale):
        """Index of the spot under a source point (with a few screen pixels of slack), the nearest first."""
        spots = self._cleanup.get('spots', ())
        hits = [(math.hypot(px - sx, py - sy) - r, i) for i, (sx, sy, r) in enumerate(spots)
                if math.hypot(px - sx, py - sy) <= r + 6 / scale]
        return min(hits)[1] if hits else None

    def _cleanup_begin(self, tool, wx, wy) -> None:
        point = self._source_pixel(wx, wy)
        self._cleanup_drag = None
        if point is None: return
        px, py, scale = point
        w, h = self._preview_size
        if not (0 <= px <= w and 0 <= py <= h): return
        self.play_button.set_active(False)
        self.preview_area.grab_focus()
        if tool == 'spots':
            spots = list(self._cleanup.get('spots', ()))
            index = self._spot_at(px, py, scale)
            if index is None:
                if len(spots) >= 512: self._toast('A clip can have at most 512 spots.'); return
                spots.append((round(px, 1), round(py, 1), float(self.spots_editor.radius))); index = len(spots) - 1
            self._spot_selected = index
            self._cleanup_drag = ('spots', index, (px, py), spots[index], tuple(spots))
            self._cleanup['spots'] = tuple(spots)
        else:
            self._cleanup_drag = ('stabilize', None, (px, py), None, self._cleanup.get('stabilize_region'))
        self.preview_area.queue_draw()

    def _cleanup_update(self, dx, dy) -> None:
        drag = self._cleanup_drag
        if drag is None: return
        kind, index, (px, py), original, _before = drag
        scale = self._source_map[2]
        w, h = self._preview_size
        qx, qy = min(max(px + dx / scale, 0), w), min(max(py + dy / scale, 0), h)
        if kind == 'spots':
            spots = list(self._cleanup['spots'])
            spots[index] = (round(original[0] + qx - px, 1), round(original[1] + qy - py, 1), original[2])
            self._cleanup['spots'] = tuple(spots)
        else:
            left, top = round(min(px, qx)), round(min(py, qy))
            width, height = round(abs(qx - px)), round(abs(qy - py))
            self._cleanup['stabilize_region'] = (left, top, width, height) if min(width, height) >= 16 else _before
        self.preview_area.queue_draw()

    def _cleanup_end(self) -> None:
        drag, self._cleanup_drag = self._cleanup_drag, None
        if drag is None: return
        if drag[0] == 'spots':
            patch = {'spots': self._cleanup['spots']}
            if not self._cleanup.get('spots_enabled'): patch['spots_enabled'] = True   # the first spot turns the tool on
            self._cleanup['spots'] = drag[4]   # so the undo step starts from the state before the drag
        else:
            patch = {'stabilize_region': self._cleanup['stabilize_region']}
            self._cleanup['stabilize_region'] = drag[4]
        self._change_cleanup(patch)

    def _cleanup_remove_spot(self, index) -> None:
        spots = list(self._cleanup.get('spots', ()))
        if index is None or not 0 <= index < len(spots): return
        del spots[index]
        self._spot_selected = None
        self._change_cleanup({'spots': tuple(spots)})

    def _cleanup_right_click(self, _gesture, _n, wx, wy) -> None:
        point = self._cleanup_viewer_tool() == 'spots' and self._source_pixel(wx, wy)
        if point: self._cleanup_remove_spot(self._spot_at(*point))

    def _cleanup_scroll(self, _controller, _dx, dy) -> bool:
        """Scroll over the Source viewer resizes the selected spot (0.5–200 px)."""
        index = getattr(self, '_spot_selected', None)
        spots = list(self._cleanup.get('spots', ()))
        if self._cleanup_viewer_tool() != 'spots' or index is None or not 0 <= index < len(spots): return False
        x, y, r = spots[index]
        spots[index] = (x, y, round(min(200., max(.5, r * (1.15 if dy < 0 else 1 / 1.15))), 1))
        self._change_cleanup({'spots': tuple(spots)})
        return True

    def _draw_cleanup_overlay(self, ctx, tool, settings, x0, y0, scale) -> None:
        ctx.set_line_width(1.5)
        if tool == 'spots':
            selected = getattr(self, '_spot_selected', None)
            for index, (x, y, r) in enumerate(self._cleanup.get('spots', ())):
                ctx.arc(x0 + x * scale, y0 + y * scale, max(3., r * scale), 0, 2 * math.pi)
                ctx.set_source_rgba(0, 0, 0, .6); ctx.set_line_width(3); ctx.stroke_preserve()
                ctx.set_source_rgb(*(palette.GUIDE if index == selected else (1, 1, 1))); ctx.set_line_width(1.5); ctx.stroke()
            return
        region = self._cleanup.get('stabilize_region')
        w, h = self._preview_size
        rx, ry, rw, rh = region if region else (w * .1, h * .1, w * .8, h * .8)
        ctx.set_source_rgb(*palette.GUIDE)
        if not region: ctx.set_dash([6, 4])
        ctx.rectangle(x0 + rx * scale, y0 + ry * scale, rw * scale, rh * scale); ctx.stroke(); ctx.set_dash([])

    def _crop_begin(self, _gesture, sx: float, sy: float) -> None:
        if (tool := self._cleanup_viewer_tool()): return self._cleanup_begin(tool, sx, sy)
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
        if self._cleanup_viewer_tool(): return self._cleanup_update(dx, dy)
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
        if self._cleanup_viewer_tool(): return self._cleanup_end()
        if self._deflicker_visible(): return self.deflicker_editor._end(gesture, dx, dy)
        if self.pan_zoom_editor.visible(): return self.pan_zoom_editor.end(dx, dy)
        if self.straighten_editor.visible(): return self.straighten_editor.end(dx, dy)
        if self._drag is not None:
            self._crop_update(gesture, dx, dy)
            self._drag = None
            self._draw_crop = False
            self._update_viewer_cursor()
            self._commit_project_from_ui()

    def _snapshot_preview(self, area, snapshot, width, height):
        bounds = Graphene.Rect().init(0, 0, width, height)
        background = Gdk.RGBA(); background.parse('#0b0c0d')
        snapshot.append_color(background, bounds)
        pixbuf = self.preview_pixbuf
        if pixbuf is None:
            self._preview_texture = self._texture_pixbuf = None
            self._warp_preview.clear(); self._warp_preview_before.clear()
            return
        self._current_texture()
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
        straightened, warped = display_settings.straighten_enabled or display_settings.transform_enabled, display_settings.warp_enabled
        stabilized = display_settings.stabilize_enabled and getattr(self, '_stabilize_ready', None) is not None
        corrected = lens_applied or straightened or warped or display_settings.pan_zoom_enabled or stabilized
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
        finished = self._finished_frame(display_settings) if framing and area is self.output_area and not source else None
        if finished is not None:
            snapshot.append_texture(finished, Graphene.Rect().init(x, y, canvas_w * scale, canvas_h * scale))
        elif corrected:
            h = geometry_matrix(display_settings, self._preview_size, self._playhead_piece()[0])
            self._warp_preview.append(snapshot, area, self._preview_texture, display_settings, self._preview_size,
                                      h, sx,sy,x-ox*sx,y-oy*sy,
                                      pan_rect=self._output_rect() if display_settings.pan_zoom_enabled else None,
                                      placement=self._stabilize_placement(display_settings) if stabilized else None,
                                      coarse=self._playhead_moving())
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
        if framing and area is self.preview_area and tool in ('spots', 'stabilize'):
            self._source_map = (x - ox * scale, y - oy * scale, scale)   # source pixels → widget, for the gestures
            self._draw_cleanup_overlay(snapshot.append_cairo(bounds), tool, settings, *self._source_map)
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
            ctx.set_source_rgb(*palette.GUIDE)
            ctx.set_line_width(1.5)
            ctx.rectangle(x, y, w, h)
            ctx.stroke()
            ctx.set_source_rgba(*palette.rgba(palette.GUIDE, 0.4))
            ctx.set_line_width(1)
            for fraction in (1 / 3, 2 / 3):
                ctx.move_to(x + w * fraction, y)
                ctx.line_to(x + w * fraction, y + h)
                ctx.move_to(x, y + h * fraction)
                ctx.line_to(x + w, y + h * fraction)
            ctx.stroke()
            ctx.set_source_rgb(*palette.GUIDE)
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
            self._scrub_preview()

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
            # Play reads proxy media, which keeps building ahead of the playhead. Only Deflicker's corrected
            # exposure (applied while decoding) still needs the separate playback cache.
            manager = self._scrub_cache_for(self._preview_path)
            self._proxy_play = manager is not None and manager.clip(manager.active) is not None
            self._proxy_waiting = self._proxy_play  # start only once playback will not have to stop again
            if self._proxy_play:
                self._clear_playback_cache_only()
            elif getattr(self, '_scrub_cache', None) is not None:
                self._scrub_cache.pause()
            if not self._proxy_play and self._playback_cache is None:
                self._playback_pending = sequence
                self._play_wait_label = self.preview_label.get_text()
                self.preview_label.set_label('Preparing playback…')
                if self._still_runner and self._thumbnail_active:
                    self._still_runner.cancel()
                self._start_still_preview()
            self._play_next = GLib.get_monotonic_time()
            self._play_source = self.add_tick_callback(self._play_preview_tick)
        else:
            if self._proxy_play and self._preview_path is not None:
                try:  # playing skipped per-file metadata; read it once for the frame Play stopped on
                    self._submit_image_work(self._scrub_metadata_worker, self._still_generation, self._preview_path)
                except RuntimeError:
                    pass
            self._proxy_play = False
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
        if self._proxy_play:
            return self._proxy_play_tick(now)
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

    def _proxy_ahead(self, limit=2000):
        """Proxy-clip indices of the frames Play shows next (to the clip's end, or around the loop), capped."""
        manager = getattr(self, '_scrub_cache', None)
        clip = manager.clip(manager.active) if manager is not None else None
        count = self._preview_count()
        if clip is None or not count:
            return None, []
        editor = getattr(self, 'timeline_editor', None)
        spans = editor.timeline.spans if editor is not None and editor.timeline else ()
        loop = not (getattr(self, '_play_all', False) and len(spans) > 1)  # Play All moves on to the next clip
        steps = count - 1 if loop else count - 1 - self._preview_index
        ahead = []
        for step in range(1, min(limit, steps) + 1):
            out = (self._preview_index + step) % count
            index = clip.index_of(self._preview_frames[self._source_preview_index(out)])
            if index is not None: ahead.append(index)
        return clip, ahead

    def _proxy_play_tick(self, now) -> bool:
        """Play from proxies: wait (with a percentage) until the frames ahead will be ready in time, then never stall
        on a frame that is still being built; the builder works ahead of the playhead meanwhile."""
        manager = getattr(self, '_scrub_cache', None)
        fps = self.output_fps.get_value() if self._preview_timing is not None else self.input_fps.get_value()
        interval = 1_000_000 / max(fps, 1)
        clip, ahead = self._proxy_ahead() if manager is not None else (None, [])
        if clip is None:
            self.play_button.set_active(False); return False
        if not ahead:
            ready = True
        elif self._proxy_waiting:
            run = next((i for i, index in enumerate(ahead) if not clip.cached(index)), len(ahead))
            missing = sum(not clip.cached(index) for index in ahead[run:])
            rate = manager.rate()
            # Enough is cached when the rest is built before the playhead reaches it (with a margin).
            ready = run == len(ahead) or (run >= min(len(ahead), 2 * fps) and rate > 0
                                           and missing / rate < 0.7 * (run + missing) / max(fps, 1))
            if not ready and self._proxy_unreachable(manager, clip, ahead[run]):
                return self._proxy_fallback()
            if not ready:
                manager.want(manager.active, ahead[run]); manager.resume(); manager.fill()
                if self._play_wait_label is None:
                    self._play_wait_label = self.preview_label.get_text()
                done = len(ahead) - missing
                self.preview_label.set_label(f'Preparing preview · {done / len(ahead):.0%} · plays when ready')
                self._play_next = now
                return True
        else:
            ready = clip.cached(ahead[0])
            if not ready:  # the builder fell behind after all: wait again rather than stutter
                self._proxy_waiting = True
                return True
        self._proxy_waiting = False
        if self._play_wait_label is not None:
            self.preview_label.set_label(self._play_wait_label); self._play_wait_label = None
        if now < self._play_next:
            return True
        self._play_next = self._play_next + interval if now - self._play_next < interval else now + interval
        if self._preview_count():  # within the clip; Play All's clip boundary is the timeline's (above)
            self._preview_index = (self._preview_index + 1) % self._preview_count()
            self._scrub_preview()
        manager.focus(manager.active, ahead[0]) if ahead else None
        self._scrub_fill()
        return True

    def _proxy_unreachable(self, manager, clip, index):
        """The frame's proxy will not be built: its window failed, the clip is over the disk budget, or nothing runs."""
        if _chunk_bounds(clip.sequence.frame_count, index)[0] in clip.failed:
            return True
        if manager.status(manager.active).state in ('over_budget', 'failed'):
            return True
        return manager.complete and not manager.busy

    def _proxy_fallback(self) -> bool:
        """Play this clip from the bounded playback cache instead (as before proxies), rather than wait forever."""
        self._proxy_play = self._proxy_waiting = False
        sequence = self._playback_sequence()
        if sequence is None:
            self.play_button.set_active(False); return False
        self._playback_pending = sequence
        if self._play_wait_label is None:
            self._play_wait_label = self.preview_label.get_text()
        self.preview_label.set_label('Preparing playback…')
        self._start_still_preview()
        return True

    def _clear_playback_cache_only(self):
        cache, self._playback_cache = self._playback_cache, None
        if cache is not None:
            cache.cancel()
            self._discard_playback_cache(cache)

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
                                    (sequence.first_number - self._preview_sequence().first_number), self._preview_timing, self._current_exposure(),
                                    0)
        except (RuntimeError, ValueError) as error:
            self._playback_prepared(generation, None, str(error))

    def _prepare_playback_worker(self, generation, sequence, runner, start_index, timing, exposure=None, reserved=0):
        cache = error = None
        try:
            cache = prepare_playback(sequence, self._preview_cache_root(), runner,
                                     lambda value, total: GLib.idle_add(self._playback_progress, generation, value, total),
                                     start_index=start_index, timing=timing, exposure=exposure, reserved_bytes=reserved)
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
        self.interface_scale.apply(self._effective_scale(values.get('interface-scale', 1.0)))
        (self.add_css_class if values.get('icon-style') == 'mono' else self.remove_css_class)('icons-mono')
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

    def _effective_scale(self, stored: float) -> float:
        """An explicit Interface scale wins; otherwise use the largest scale that fits this monitor."""
        try:
            store = self.settings_store
            # GSettings aborts on unknown keys, so an older installed schema counts as "not set".
            explicit = (store is not None and store.props.settings_schema.has_key("interface-scale")
                        and store.get_user_value("interface-scale") is not None)
        except (TypeError, ValueError):
            explicit = False
        return stored if explicit else self._fit_scale

    def _fit_interface_to_monitor(self, monitor=None) -> None:
        if monitor is None:
            surface = self.get_surface()
            monitor = self.get_display().get_monitor_at_surface(surface) if surface else None
        if monitor is None:
            return
        geometry = monitor.get_geometry()
        self._fit_scale = fitting_scale(geometry.width, geometry.height)
        self.interface_scale.apply(self._effective_scale(_preference_value(self.settings_store, "interface-scale", 1.0)))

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


def _start_stall_watchdog(handle, seconds: float = 3.) -> None:
    """Dump every thread's stack once per stall when the GTK main loop stops for ``seconds``.

    The desktop's "not responding" dialog appears at about 5 s, so the dump lands before the user kills the app.
    """
    import faulthandler, time
    beat = [time.monotonic()]
    def heartbeat():
        beat[0] = time.monotonic(); return True
    GLib.timeout_add(500, heartbeat)
    import collections, sys, traceback
    main = threading.main_thread().ident
    def watch():
        reported = None
        while True:
            time.sleep(.5)
            stalled = time.monotonic() - beat[0]
            if stalled >= seconds and reported != beat[0]:
                reported = beat[0]
                print(f"--- main loop stalled {stalled:.1f} s at {time.strftime('%Y-%m-%d %H:%M:%S')}", file=handle, flush=True)
                faulthandler.dump_traceback(file=handle, all_threads=True)
                # One snapshot can land on any callback: sample the main thread for the rest of the stall.
                samples = collections.Counter()
                while reported == beat[0] and sum(samples.values()) < 300:
                    frame = sys._current_frames().get(main)
                    if frame is not None:
                        samples[''.join(traceback.format_stack(frame, limit=8)[::-1])] += 1
                    time.sleep(.2)
                print(f"--- main thread samples over the stall ({sum(samples.values())}, most common first):", file=handle)
                for stack, count in samples.most_common(4):
                    print(f"[{count}x]\n{stack}", file=handle)
                handle.flush()
    threading.Thread(target=watch, name='stall-watchdog', daemon=True).start()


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
        _start_stall_watchdog(_HANG_DUMP)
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


# The workspace is designed for 1920 × 1080: open at least that big, or maximized where it cannot fit.
WINDOW_WIDTH, WINDOW_HEIGHT = 1920, 1080


def _monitor_size() -> tuple[int, int] | None:
    """Logical size of the first monitor (Wayland gives no window position, so which one we open on is up to the compositor)."""
    display = Gdk.Display.get_default()
    monitors = display.get_monitors() if display else None
    if not monitors or monitors.get_n_items() == 0: return None
    geometry = monitors.get_item(0).get_geometry()
    return geometry.width, geometry.height


def _saved_window_size(settings) -> tuple[int, int] | None:
    try:
        if settings and settings.props.settings_schema.has_key("window-width"):
            size = settings.get_int("window-width"), settings.get_int("window-height")
            return size if min(size) > 0 else None
    except Exception:
        pass
    return None


def _open_size(saved: tuple[int, int] | None, monitor: tuple[int, int] | None) -> tuple[int, int]:
    """Last size, but never under 1920 × 1080 nor (when known) over the monitor."""
    width, height = saved or (WINDOW_WIDTH, WINDOW_HEIGHT)
    width, height = max(width, WINDOW_WIDTH), max(height, WINDOW_HEIGHT)
    if monitor: width, height = min(width, max(WINDOW_WIDTH, monitor[0])), min(height, max(WINDOW_HEIGHT, monitor[1]))
    return width, height


def _opens_maximized(remembered: bool, monitor: tuple[int, int] | None) -> bool:
    """Maximize when it was maximized last time, or when a 1920 × 1080 window would not fit with panels."""
    return remembered or (monitor is not None and (monitor[0] <= WINDOW_WIDTH or monitor[1] <= WINDOW_HEIGHT))


def _frame_images(data, width, height):
    """An RGB frame as a pixbuf and a GPU texture sharing one buffer (any thread)."""
    buffer = GLib.Bytes.new(data)
    pixbuf = GdkPixbuf.Pixbuf.new_from_bytes(buffer, GdkPixbuf.Colorspace.RGB, False, 8, width, height, width * 3)
    return pixbuf, Gdk.MemoryTexture.new(width, height, Gdk.MemoryFormat.R8G8B8, buffer, width * 3)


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


def _preference_value(settings: Gio.Settings | None, key: str, default):
    try:
        return read_preferences(settings=settings)["values"].get(key, default)
    except (OSError, ValueError, RuntimeError):
        return default


_FINISHED_RAM = SimpleNamespace(frames=OrderedDict(), bytes=0, cap=None)   # decoded finished frames, LRU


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
    def warm():   # the hardware probe (a short subprocess) runs once, before the first preview needs it
        from .hardware import gpu_allowed
        try: gpu_allowed(runtime_values().get('processing-backend', 'auto'))
        except Exception: pass
    threading.Thread(target=warm, name='hardware-probe', daemon=True).start()
    app = TimelapseMaker()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())
