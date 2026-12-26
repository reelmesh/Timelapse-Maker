"""One cancellable, generation-checked paused preview shared by Edit and Deliver."""
from dataclasses import dataclass, replace
from time import monotonic

from gi.repository import Gdk, GLib, Gtk, Gsk, Pango

from .deflicker import _signature
from .engine import trimmed_sequence
from .preview import frame_preview, output_size
from .project import Project
from .runner import FFmpegRunner
from .viewer import result_viewer, viewport, visible_tiles


def append_tile(snapshot, texture, bounds):
    """Keep neighbouring source pixels distinct when inspecting a native-resolution tile."""
    if hasattr(snapshot, 'append_scaled_texture'):
        snapshot.append_scaled_texture(texture, Gsk.ScalingFilter.NEAREST, bounds)
    else:
        snapshot.append_texture(texture, bounds)


def proof_settings(settings, final):
    # A tool works on its original-pixel domain. Delivery scaling belongs to Final.
    return settings if final else replace(settings, scale="original", custom_width=None, custom_height=None, scale_policy="legacy")


@dataclass(frozen=True)
class ProofPixels:
    signature: str
    tiles: tuple  # validated RGB48 PNGs, never GPU textures

    def get_byte_length(self):
        return sum(len(png) for _, _, png in self.tiles)


def render_proof(sequence, settings, tick, regions, root, runner, progress, cached=None):
    """Use the same processing as CLI/MCP. Never combine tiles from two revisions."""
    project = Project(settings=settings)
    source = trimmed_sequence(sequence, settings)
    signature = _signature(source, runner._cancelled.is_set)
    if cached is None or cached.signature != signature:
        tiles = []
        for region in regions or (None,):
            metadata, png = frame_preview(project, sequence, root, runner, output_frame=tick,
                                          region=region, status=progress)
            tiles.append((metadata["width"], metadata["height"], png))
        cached = ProofPixels(signature, tuple(tiles))
    images = []
    for region, (width, height, png) in zip(regions or (None,), cached.tiles, strict=True):
        if runner._cancelled.is_set():
            raise ValueError("Preview cancelled.")
        texture = Gdk.Texture.new_from_bytes(GLib.Bytes.new(png))
        if (texture.get_width(), texture.get_height()) != (width, height):
            raise ValueError("Decoded preview dimensions changed.")
        images.append((region, texture))
    if signature != _signature(source, runner._cancelled.is_set):
        raise ValueError("The photographs changed during preview. Rescan before trying again.")
    return images, cached


class Proof:
    def __init__(self, window):
        self.window = window
        self.quality, self.final = "Auto", False
        self.key = self.runner = self.timer = None
        self.images = ()
        self.generation = 0
        self.status = self.detail = ""
        self.photo = None
        self.buttons = []
        self.controls = []
        self._pending_status = None
        self._scheduled = False
        self._force_render = False

    def control(self, *, delivery=False):
        button = Gtk.MenuButton(css_classes=["flat"], hexpand=True, halign=Gtk.Align.FILL)
        label = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, width_chars=9, max_width_chars=32)
        button.set_child(label)
        button.set_tooltip_text("Preview quality, processing details, retry and cancel")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        detail = Gtk.Label(xalign=0, wrap=True, max_width_chars=42, selectable=True)
        box.append(detail)
        box.append(Gtk.Separator())
        buttons = {}
        for choice, text in (("Auto", "Auto · refine when paused"), ("Interactive", "Interactive · quick adjustments"),
                             ("Accurate", "Accurate · processed viewer image"), ("1:1", "1:1 · inspect output pixels")):
            radio = Gtk.CheckButton(label=text, active=choice == self.quality)
            if buttons:
                radio.set_group(buttons["Auto"])
            radio.connect("toggled", lambda b, mode=choice: self.select(mode) if b.get_active() else None)
            box.append(radio)
            buttons[choice] = radio
        if not delivery:
            final = Gtk.CheckButton(label="Show final result in Edit", active=self.final,
                                    tooltip_text="Include later tools and delivery scaling. Switch off to edit handles.")
            final.connect("toggled", lambda b: self.set_final(b.get_active()))
            box.append(final)
            self.final_choice = final
        row = Gtk.Box(spacing=8)
        retry = Gtk.Button(label="Retry preview")
        retry.connect("clicked", lambda *_: self.retry())
        row.append(retry)
        cancel = Gtk.Button(label="Cancel preview")
        cancel.connect("clicked", lambda *_: self.cancel())
        row.append(cancel)
        box.append(row)
        tasks = Gtk.Button(label="Background tasks…")
        def show_tasks(*_):
            from .activity_ui import Activity
            button.popdown()
            Activity(self.window).present(self.window)
        tasks.connect("clicked", show_tasks)
        box.append(tasks)
        button.set_popover(Gtk.Popover(child=box))
        button.get_popover().connect('show', lambda *_: self._sync_controls())
        self.controls.append((button, retry))
        self.buttons.append((label, detail, buttons, cancel))
        self.note("Choose a sequence", "Select an included sequence to review its output.")
        return button

    def select(self, quality, *, preserve_zoom=False):
        if self.quality == quality:
            return
        previous, self.quality = self.quality, quality
        for _, _, buttons, _ in self.buttons:
            buttons[quality].set_active(True)
        w = self.window
        w.play_button.set_active(False)
        if quality == "1:1":
            viewport(w, w.output_area, create=True).scale = 1
        elif previous == "1:1" and not preserve_zoom:
            viewport(w, w.output_area, create=True).scale = 0
        self.invalidate()
        w._redraw_viewers()

    def set_final(self, active):
        if active == self.final:
            return
        self.final = active
        self.final_choice.set_active(active)
        self.invalidate()
        self.window._redraw_viewers()

    @property
    def cancelable(self):
        return self.timer is not None or self.runner is not None and not self.runner._cancelled.is_set()

    def retry_reason(self):
        w = self.window
        if w._rendering:
            return "Wait for delivery to finish."
        if w._playing:
            return "Pause playback to retry the preview."
        if not w._preview_path:
            return "Select a sequence to preview."
        if self.cancelable:
            return "Cancel the current preview before retrying."
        if w._still_error:
            return ""
        if not result_viewer(w).get_mapped() or w.tabs['Framing'].get_active() and w._comparing():
            return "Show the result to retry the processed preview."
        if self.quality == "Interactive" and not w.tool_settings.mode:
            return "Choose Auto, Accurate or 1:1 to process a paused frame."
        return ""

    def _sync_controls(self):
        reason = self.retry_reason()
        for button, retry in self.controls:
            status = f"{self.quality} · {self.status}"
            button.set_tooltip_text(status + "\nChoose preview quality, review processing or retry.")
            button.update_property([Gtk.AccessibleProperty.LABEL, Gtk.AccessibleProperty.DESCRIPTION],
                                   ["Preview quality", status + ". " + self.detail])
            retry.set_sensitive(not reason)
            retry.set_tooltip_text(reason or "Reprocess the current frame.")
        for _, _, _, cancel in self.buttons:
            cancel.set_sensitive(self.cancelable)
            cancel.set_tooltip_text("Stop refining this frame." if self.cancelable else "No preview is in progress.")

    def note(self, status, detail=""):
        # GTK can ask for a frame during allocation. Change label sizes on the next main turn.
        new = (status, detail or status, self.cancelable, self.quality)
        if self._pending_status == new:
            return
        self._pending_status = new
        if not self._scheduled:
            self._scheduled = True
            GLib.idle_add(self._publish)

    def _publish(self):
        self._scheduled = False
        if self.window._closed:
            return False
        self.status, self.detail = self._pending_status[:2]
        for label, detail, _, _ in self.buttons:
            label.set_label(self.status)
            detail.set_label(self.detail)
        self._sync_controls()
        return False

    def invalidate(self):
        self.generation += 1
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = None
        if self.runner:
            self.runner.cancel()
        self.key = None
        self.photo = None
        self.images = ()

    def pause(self, status, detail=""):
        """A missing frame or a source-only view must retire the previous output."""
        if self.key is not None:
            self.invalidate()
        self.note(status, detail)
        return ()

    def contact_sheet(self):
        self.pause("Trim · Contact sheet", "Select another tool to inspect the processed result.")

    def cancel(self):
        key, photo = self.key, self.photo
        self.invalidate()
        self.key, self.photo = key, photo
        self.note("Preview cancelled", "The edit is unchanged. Choose Retry preview to refine this frame again.")
        result_viewer(self.window).queue_draw()

    def retry(self):
        w = self.window
        self.invalidate()
        self._force_render = True
        w._finished_failed = False
        w._cancel_finished_recipe()
        w._finished_memo = None
        if cache := getattr(w, '_finished_cache', None):
            # Reopen the current recipe so previously failed windows are eligible for a retry.
            cache.set_clips([], None)
        if w._still_error and w._preview_path:
            w._request_still_preview(w._preview_path)
        result_viewer(w).queue_draw()

    def request(self, area, settings, stage, geometry, width, height, *, comparison=False):
        """Return verified images for this exact viewer, or request only the most recent target."""
        w = self.window
        if w._closed or w._rendering or w._playing or getattr(w, '_motion_source', None):
            return self.pause("Paused for export" if w._rendering else "Interactive · " + stage)
        if self.quality == "Interactive" and not comparison:
            return self.pause("Interactive · " + stage, "Approximation for quick feedback. Choose Accurate to check all corrections.")
        sequence = w._preview_sequence()
        if sequence is None or not w._preview_path or w._shown_path != w._preview_path:
            return self.pause(w._still_error or "Loading frame…")
        regions = ()
        if viewport(w, area).scale >= 1:
            try:
                canvas = output_size(settings, w._preview_size)
            except ValueError as error:
                return self.pause("Check output size", str(error))
            regions = visible_tiles(width, height, *canvas, geometry)
            if not regions:
                return self.pause("Zoom in for detail", "The visible area exceeds four full-resolution tiles.")
        key = (area, id(sequence), w._still_generation, w._preview_index, settings, stage, regions)
        if self.key != key:
            self.invalidate()
            self.key = key
            index = (w.tool_settings.clock.source_index(w._preview_index) if comparison
                     else w._source_preview_index(w._preview_index))
            self.photo = (f"Generated photo {index+1:,}" if any(i == index for i, *_ in settings.gap_repairs)
                          else sequence.frames[index].name)
            delay = 260 if self.quality == "Auto" and not comparison else 85
            self.timer = GLib.timeout_add(delay, self._start, self.generation, sequence)
            self.note("Interactive · " + stage, "Showing a temporary image while the processed preview is prepared.")
        return self.images

    def _start(self, generation, sequence):
        w = self.window
        if generation != self.generation:
            return False
        self.timer = None
        area, _, still, tick, settings, stage, regions = self.key
        if (w._closed or w._rendering or w._playing or not area.get_mapped() or w._preview_path != w._shown_path
                or still != w._still_generation or tick != w._preview_index or sequence is not w._preview_sequence()):
            self.invalidate()
            return False
        if self.runner or (w._still_runner and not w._still_runner._cancelled.is_set()) or w._detail_runner:
            self.timer = GLib.timeout_add(60, self._start, generation, sequence)
            return False
        for name in ('_scrub_cache', '_finished_cache'):
            cache = getattr(w, name, None)
            if cache:
                cache.pause()
        runner = self.runner = FFmpegRunner()
        root = w._preview_cache_root()
        runner.analysis_cache = root / 'analyses'
        # Output time and the full recipe matter for animated framing, repairs and temporal effects.
        recipe = replace(settings, output_basename="") if settings.output_basename else settings
        slot = ("proof", sequence.pattern, sequence.first_number, sequence.frame_count, recipe, tick, stage, regions)
        cached = None if self._force_render else w._cached_proof(slot)
        self._force_render = False
        self.note("Refining · " + stage, f"{self.photo} · Output frame {tick+1:,} · {stage}")
        last = 0
        def progress(phase, _index, _count, _name, frame, total):
            nonlocal last
            if monotonic() - last >= .15:
                last = monotonic()
                GLib.idle_add(self._progress, generation, phase, frame, total)
        def work():
            try:
                images, pixels = render_proof(sequence, settings, tick, regions, root, runner, progress, cached)
            except Exception as error:
                GLib.idle_add(self._done, generation, (), str(error))
            else:
                GLib.idle_add(self._done, generation, images, None, slot, pixels)
        try:
            w._submit_image_work(work)
        except RuntimeError as error:
            self._done(generation, (), str(error))
        return False

    def _progress(self, generation, phase, frame, total):
        if self.runner and self.generation == generation:
            progress = f"{phase} · {frame:,} of {total:,}" if total else phase
            self.note("Refining · " + self.key[5], f"{self.photo} · Output frame {self.key[3]+1:,}\n{progress}")
        return False

    def _done(self, generation, images, error, slot=None, pixels=None):
        self.runner = None
        w = self.window
        if w._closed:
            return False
        if generation == self.generation:
            area, sequence, still, tick, _, stage, regions = self.key
            if (still != w._still_generation or tick != w._preview_index or not area.get_mapped()
                    or sequence != id(w._preview_sequence()) or w._preview_path != w._shown_path):
                self.invalidate()
            elif error:
                self.note("Preview failed · Retry", error + "\nChoose Interactive to keep editing.")
            else:
                self.images = images
                w._remember_finished(slot, pixels)
                sampling = "Output pixels" if regions else "Viewer resolution"
                self.note(f"Ready · {stage}", f"{self.photo} · {sampling} · Output frame {tick+1:,}\n"
                          + ("All corrections applied before encoding." if stage == "Final result" else stage))
            area.queue_draw()
        if not w._rendering:
            w._schedule_fill(0)
            w._finished_fill()
        return False
