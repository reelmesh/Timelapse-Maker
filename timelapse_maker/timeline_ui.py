"""Output-clock clip navigation; source and effect editors retain local coordinates."""
from dataclasses import replace

from pathlib import Path

import cairo
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, PangoCairo

from .window_lifetime import own_controller
from .ui_scale import current_scale
from .operations import project_timeline
from .palette import (AMBER, CLIP, DIM, FRAME_TOOL, INK, LINE, LINE_STRONG, MARKER, MUTED, PANEL, PANEL_2, PLAYHEAD,
                      RAISED, SELECTION, SELECTION_BG, SUCCESS, TIME_TOOL)
from .timeline import EDIT_KINDS, ReviewRange, display_layout, edit_kinds
from .engine import TimingMap
from .project import SequenceRef

BADGES = {'lens': 'Lens', 'crop': 'Crop', 'straighten': 'Level', 'transform': 'Transform', 'pan_zoom': 'Pan', 'warp': 'Warp',
          'trim': 'Trim', 'retime': 'Speed', 'deflicker': 'Deflicker', 'ramp': 'Ramp', 'color_drift': 'Drift',
          'spots': 'Spots', 'stabilize': 'Stabilize', 'denoise': 'Denoise'}
TIME_KINDS = frozenset({'trim', 'retime', 'deflicker', 'ramp', 'color_drift', 'denoise'})
SNAP_PX = 8                              # px: edits, the blade and scrubs snap to targets this close
SLIDE_BAND = 14                          # px at the bottom of a clip: Trim slides there (Resolve: over the name)
PAD, RULER, HEADER = 12, 24, 22        # px: side inset, ruler, clip title band (prototype .lanes/.ruler/.chd)
TAG_TOP = RULER - 9                      # leave the first 15 px clear for timecode
LANE_TOP = RULER + 6                     # clips sit 6 px inside the track
AREA_HEIGHT = LANE_TOP + HEADER + 48 + 6  # minimum: title band plus a short filmstrip
TIMELINE_HEIGHT = 208                    # opening height of the whole panel (DESIGN.md Layout)
BAR_TIP = 'Green: ready to scrub · Amber: effects still rendering · Grey: no proxy yet'
_ICON_FILES = {'lens': 'lens', 'crop': 'crop', 'straighten': 'straighten', 'transform': 'transform', 'pan_zoom': 'pan-zoom', 'warp': 'warp',
               'trim': 'trim', 'retime': 'retime', 'deflicker': 'deflicker', 'ramp': 'ramp', 'color_drift': 'color-drift',
               'spots': 'spots', 'stabilize': 'stabilize', 'denoise': 'denoise'}
_ICON_DIR = Path(__file__).with_name('icons') / 'symbolic'
_icons = {}


def _hex(colour):
    return '#' + ''.join(f'{round(c * 255):02x}' for c in colour)


def badge_icon(kind, mono=False, size=24):
    """The tool's two-tone icon as a pixbuf: accent part in the family colour (neutral when mono)."""
    key = (kind, mono, size)
    if key not in _icons:
        accent = _hex(MUTED if mono else badge_colours(kind)[0])
        parts = (_ICON_DIR / f'tm-{_ICON_FILES[kind]}-symbolic.svg').read_text().split('<path')
        svg = parts[0] + ''.join('<path' + part.replace('#2e3436', accent if 'class="' in part.split('>')[0] else _hex(MUTED))
                                 for part in parts[1:])
        loader = GdkPixbuf.PixbufLoader()
        loader.set_size(size, size)
        loader.write(svg.encode()); loader.close()
        _icons[key] = loader.get_pixbuf()
    return _icons[key]


def format_timecode(frame, fps):
    """HH:MM:SS:FF; fractional rates count non-drop at the nominal integer rate (29.97 → 30)."""
    base = max(1, round(fps))
    seconds, frames = divmod(max(0, int(frame)), base)
    return f'{seconds // 3600:02}:{seconds // 60 % 60:02}:{seconds % 60:02}:{frames:02}'


def _active_index(editor):
    """A scrub changes the frame, while the immutable timeline and clip usually stay put."""
    timeline, ref = editor.timeline, editor.owner.active_ref
    if timeline is None:
        return None
    cached = getattr(editor, '_current_span', None)
    if cached is None or cached[0] is not timeline or cached[1] != ref:
        index = next((i for i, span in enumerate(timeline.spans) if span.reference == ref), None)
        editor._current_span = timeline, ref, index
    return editor._current_span[2]


def badge_colours(kind, mono=False):
    """(fill, text) for an edit pill: family tint with dark text (≥7:1), or neutral when icons are mono."""
    if mono: return RAISED, MUTED
    return (TIME_TOOL if kind in TIME_KINDS else FRAME_TOOL), PANEL


def ruler_step(scale, fps, min_px=100):
    """Smallest frame step whose labels sit at least ``min_px`` apart at ``scale`` px per frame."""
    base = max(1, round(fps))
    steps = [f for f in (1, 2, 5, 10) if f < base] + [base * s for s in (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600)]
    step = next((step for step in steps if step * scale >= min_px), steps[-1])
    while scale > 0 and step * scale < min_px: step *= 2
    return step


class TimelineEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.owner = owner
        self.timeline = None
        self._project = None
        self._catalog = None
        self._zoom = 1
        self._zoom_anchor = None
        self._last_position = None
        self._resume = None
        self._resuming = False
        self._drag = None
        self._tiles = {}
        self.layout = ()   # the exported clips in display order
        self._display_clips = {}
        self._markers = []
        self._marker_lookup = frozenset()
        self._total = 1    # display-axis frames
        self._checks = []  # Export checkbox hit areas from the last draw: (x0, x1, DisplayClip)
        # Transport: the owner places it under the viewers (prototype .transport), not in this panel.
        header = Gtk.CenterBox(css_classes=['transport-header'])
        self.transport_header = header
        clock = Gtk.Box(spacing=10, valign=Gtk.Align.CENTER)
        self.timecode = Gtk.Label(label=format_timecode(0, 1), xalign=0, css_classes=['timecode', 'numeric'])
        self.clip_timecode = Gtk.Label(xalign=0, css_classes=['dim-label', 'caption', 'numeric'])
        clock.append(self.timecode); clock.append(self.clip_timecode)
        header.set_start_widget(clock)
        self.transport = Gtk.Box(spacing=6)
        header.set_center_widget(self.transport)
        tools = Gtk.Box(spacing=8, valign=Gtk.Align.CENTER)
        header.set_end_widget(tools)
        self.cancel_buffer = Gtk.Button(label='Cancel buffering', visible=False)
        self.cancel_buffer.connect('clicked', lambda *_: self.cancel_resume())
        tools.append(self.cancel_buffer)
        self.frame_info = Gtk.Label(xalign=1, css_classes=['dim-label', 'caption', 'numeric'])
        tools.append(self.frame_info)
        # Panel toolbar (prototype .tlbar): title, summary, move, selection status, zoom.
        bar = Gtk.Box(spacing=8, css_classes=['timeline-bar'])
        self._bar = bar
        bar.append(Gtk.Label(label='Timeline', css_classes=['heading']))
        self.caption = Gtk.Label(xalign=0, ellipsize=3, css_classes=['dim-label'])
        bar.append(self.caption)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        # Edit modes (Resolve's Selection / Trim / Blade): what the pointer does on the clips.
        self.modes, self._syncing_modes = {}, False
        mode_box = Gtk.Box(css_classes=['linked', 'timeline-modes'])
        for mode, icon, tip in (('select', 'tm-select-symbolic', 'Select (A): click a piece to select it; Delete removes it and closes the gap'),
                                ('trim', 'tm-trim-symbolic', 'Trim (T): drag an edit point. On the cut: Roll (length kept); beside it: Ripple that side'),
                                ('blade', 'tm-blade-symbolic', 'Blade (B): click a clip to cut it there')):
            button = Gtk.ToggleButton(icon_name=icon, tooltip_text=tip, css_classes=['flat'], active=mode == 'select')
            button.update_property([Gtk.AccessibleProperty.LABEL], [tip.split(' (')[0]])
            if self.modes: button.set_group(self.modes['select'])
            button.connect('toggled', lambda b, m=mode: b.get_active() and not self._syncing_modes and self.owner._set_timeline_tool(m))
            self.modes[mode] = button; mode_box.append(button)
        # Snapping (N) and markers (M), as in Resolve: edits, the blade and scrubs snap to the playhead, markers
        # and edit points; a marker sits on a source frame, so it stays on the same picture through trims.
        self.snap_button = Gtk.ToggleButton(icon_name='tm-snap-symbolic', active=True, css_classes=['flat', 'tl-snap'],
                                            tooltip_text='Snapping (N): trims, the blade and scrubs snap to the playhead, markers and edit points')
        self.snap_button.update_property([Gtk.AccessibleProperty.LABEL], ['Snapping'])
        self.snap_button.connect('toggled', lambda b: b.set_icon_name('tm-snap-symbolic' if b.get_active() else 'tm-snap-off-symbolic'))
        self.marker_button = Gtk.Button(icon_name='tm-marker-symbolic', css_classes=['flat', 'tl-marker'],
                                        tooltip_text='Marker (M): add or remove a marker at the playhead. Shift+Up/Down go to the previous/next marker')
        self.marker_button.update_property([Gtk.AccessibleProperty.LABEL], ['Add or remove marker'])
        self.marker_button.connect('clicked', lambda *_: self.owner._toggle_marker())
        edit_box = Gtk.Box(css_classes=['linked'])
        edit_box.append(self.snap_button); edit_box.append(self.marker_button)
        self.review = None
        self.loop = Gtk.MenuButton(icon_name='media-playlist-repeat-symbolic', css_classes=['flat'],
                                   tooltip_text='Loop part of the output without trimming')
        self.loop.update_property([Gtk.AccessibleProperty.LABEL], ['Review loop'])
        options = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin_start=6,
                          margin_end=6, margin_top=6, margin_bottom=6)
        self.loop.set_popover(Gtk.Popover(child=options))
        self.loop_info = Gtk.Label(label='Review loop', xalign=0, css_classes=['heading'])
        options.append(self.loop_info)
        length = Gtk.Box(spacing=8)
        length.append(Gtk.Label(label='Length in seconds', xalign=0, hexpand=True))
        self.loop_duration = Gtk.SpinButton.new_with_range(1, 60, 1)
        self.loop_duration.set_value(3)
        self.loop_duration.update_property([Gtk.AccessibleProperty.LABEL], ['Loop length in seconds'])
        length.append(self.loop_duration)
        options.append(length)
        for action, title in (('around', 'Loop around playhead'), ('markers', 'Loop between markers'),
                              ('clear', 'End loop')):
            button = Gtk.Button(label=title, action_name='win.loop-' + action, css_classes=['flat'])
            options.append(button)
        edit_box.append(self.loop)
        self.mode_box = Gtk.Box(spacing=6)
        self.mode_box.append(mode_box); self.mode_box.append(edit_box)
        bar.append(self.mode_box)
        self.mode_separator = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        bar.append(self.mode_separator)
        self.earlier = Gtk.Button(icon_name='go-previous-symbolic', tooltip_text='Move whole clip earlier', css_classes=['flat'])
        self.later = Gtk.Button(icon_name='go-next-symbolic', tooltip_text='Move whole clip later', css_classes=['flat'])
        for button, direction in ((self.earlier, -1), (self.later, 1)):
            button.update_property([Gtk.AccessibleProperty.LABEL], [button.get_tooltip_text()])
            button.connect('clicked', lambda _, d=direction: self.move(d)); bar.append(button)
        self.status = Gtk.Label(xalign=1, hexpand=True, ellipsize=1, css_classes=['dim-label', 'caption', 'numeric'])
        bar.append(self.status)
        bar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        for icon, factor, name in (('list-remove-symbolic', .5, 'Zoom out'), ('list-add-symbolic', 2, 'Zoom in')):
            button = Gtk.Button(icon_name=icon, tooltip_text=f'{name} around the playhead', css_classes=['flat'])
            button.update_property([Gtk.AccessibleProperty.LABEL], [name])
            button.connect('clicked', lambda _, f=factor: self.zoom(f))
            bar.append(button)
        fit = Gtk.Button(tooltip_text='Fit the whole output timeline', css_classes=['flat'])
        fit.update_property([Gtk.AccessibleProperty.LABEL], ['Fit the whole output timeline'])
        content = Gtk.Box(spacing=4)
        self._fit_label = Gtk.Label(label='Fit')
        content.append(Gtk.Image(icon_name='zoom-fit-best-symbolic')); content.append(self._fit_label)
        fit.set_child(content)
        fit.connect('clicked', lambda *_: self.fit())
        bar.append(fit)
        self.append(bar)
        hint = ('Click or drag to seek. Drag a clip title to reorder; click its Export box to include or exclude it. '
                'Arrow keys step; Home/End seek; Space toggles Export for the selected clip.')
        self._hint = hint
        self.area = Gtk.DrawingArea(height_request=AREA_HEIGHT, hexpand=True, vexpand=True, focusable=True, tooltip_text=hint)
        self.area.update_property([Gtk.AccessibleProperty.DESCRIPTION], [hint])
        self.area.update_property([Gtk.AccessibleProperty.LABEL], ['Output timeline'])
        self.area.set_draw_func(self._draw)
        gesture = Gtk.GestureDrag(button=1)
        gesture.connect('drag-begin', self._begin)
        gesture.connect('drag-update', self._scrub)
        gesture.connect('drag-end', self._end)
        own_controller(self.area, gesture)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._key)
        own_controller(self.area, keys)
        motion = Gtk.EventControllerMotion()
        motion.connect('motion', self._hover)
        motion.connect('leave', lambda *_: self._hover(None, None, None))
        own_controller(self.area, motion)
        self._hover_x = None
        self._snap_frame = None   # display frame the current edit, blade or scrub is snapped to (drawn as a line)
        self._trim_drag = None
        self.selected = None   # (clip ref, source frame where the selected piece starts)
        self.scroll = Gtk.ScrolledWindow(child=self.area, vexpand=True,
            vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        # Scrubbing moves the needle without rerasterizing the ruler, photos and clip badges.
        self._playhead = Gtk.DrawingArea(can_target=False, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self._playhead.set_draw_func(self._draw_playhead)
        canvas = Gtk.Overlay(child=self.scroll)
        canvas.add_overlay(self._playhead)
        adjustment = self.scroll.get_hadjustment()
        self._scroll_handlers = (adjustment.connect("changed", self._allocated),
                                 adjustment.connect('value-changed', self._scrolled))
        self.append(canvas)

    def close(self):
        """Drop only the timeline's callbacks, preserving widgets held by pending work."""
        if self._scroll_handlers:
            adjustment = self.scroll.get_hadjustment()
            for handler in self._scroll_handlers:
                if adjustment.handler_is_connected(handler):
                    adjustment.disconnect(handler)
            self._scroll_handlers = ()
            self.area.set_draw_func(None)
            self._playhead.set_draw_func(None)

    def _scrolled(self, _adjustment):
        self.area.queue_draw()
        self._playhead.queue_draw()

    @property
    def position(self):
        index = _active_index(self)
        if index is None:
            return 0
        span = self.timeline.spans[index]
        local = min(self.owner._preview_index, span.end_frame - span.start_frame - 1)
        if self.owner._preview_timing is None:
            # Source browsing converts to the first output tick reaching this source.
            lo, hi = 0, span.timing.moving_frames - 1
            while lo < hi:
                mid = (lo + hi) // 2
                if span.timing.source_index(mid) < self.owner._preview_index: lo = mid + 1
                else: hi = mid
            local = lo
        return span.start_frame + max(0, local)

    def sync(self):
        project = self.owner._project_from_ui()
        if self.selected is not None:  # a piece that an edit removed or merged is no longer selected
            ref, start = self.selected
            try: pieces = TimingMap(project.settings_for(ref), self._frame_count(ref)).pieces
            except ValueError: pieces = ()
            if not any(start == piece[0] for piece in pieces): self.selected = None
        if project != self._project or self._catalog is not self.owner.sequences:
            previous, old_timeline = self._project, self.timeline
            self._project = project
            self._catalog = self.owner.sequences
            try:
                self.timeline = project_timeline(project, self.owner.sequences)
            except ValueError as error:
                self.timeline = None
                self.caption.set_label(str(error))
            try:
                # Only what the import chose is shown; an excluded clip keeps its slot in the order for re-inclusion.
                chosen = set(project.selected_sequences)
                self.layout = display_layout(project, [s for s in self.owner.sequences if SequenceRef.of(s) in chosen],
                                             self.timeline)
            except ValueError:
                self.layout = ()
            self._current_span = None
            self._display_clips = {clip.reference: clip for clip in self.layout if clip.span is not None}
            # A marker moves only with the project or its source timing, never with the playhead.
            self._markers = (sorted(frame for clip in self._display_clips.values()
                                    for frame in self._marker_frames(clip)) if project.markers else [])
            self._marker_lookup = frozenset(self._markers)
            self._total = max(1, self.layout[-1].end if self.layout else self.timeline.output_frames if self.timeline else 1)
            if self.review and (not self.timeline or previous is None or project.markers != previous.markers
                                or old_timeline != self.timeline):
                self.clear_review()
        excluded = sum(not clip.included for clip in self.layout)
        if self.timeline is not None:
            count = len(self.timeline.spans)
            self.caption.set_label(f'Output time · {count} clip{"" if count == 1 else "s"} · {self.timeline.duration:.2f} s'
                                   + (f' · {excluded} not exported' if excluded else ''))
        elif excluded:
            self.caption.set_label(f'No clips in export · {excluded} not exported')
        active = _active_index(self)
        enabled = not self.owner._rendering and active is not None
        self.loop.set_sensitive(enabled)
        self.earlier.set_sensitive(enabled and active > 0)
        self.later.set_sensitive(enabled and active + 1 < len(self.timeline.spans))
        delivering = self.get_parent() is getattr(self.owner, 'deliver_timeline_slot', None)
        for widget in (self.mode_box, self.mode_separator): widget.set_visible(not delivering)  # editing is for Edit
        self._delivery_summary(self.scroll.get_hadjustment())
        if not delivering and active is not None:
            span = self.timeline.spans[active]
            self.status.set_markup(f'Selected <span foreground="{_hex(INK)}" weight="600">{GLib.markup_escape_text(self.owner._edit_name(span.sequence))}</span> · '
                                   f'Clip {span.timing.duration:.2f} s · Project {self.timeline.duration:.2f} s')
        elif not delivering or not self.timeline:
            self.status.set_text('')
        self.area.queue_draw()
        self.sync_position()

    def _delivery_summary(self, adjustment):
        # Deliver shares its width with the settings and queue. Keep counts and time readable at fit or zoom.
        delivering = self.timeline is not None and self.get_parent() is getattr(self.owner, 'deliver_timeline_slot', None)
        width = adjustment.get_page_size() / current_scale()
        compact = delivering and 0 < width < 660
        self.caption.set_visible(not compact)
        self._bar.set_spacing(4 if compact else 8)
        self._fit_label.set_visible(not compact or width >= 420)
        if delivering:
            count = len(self.timeline.spans)
            total = len(self.layout) or count
            summary = f'{count} of {total} sequence{"" if total == 1 else "s"} included'
            self.status.set_text(f'{count}/{total} · {self.timeline.duration:.2f} s' if compact else summary)
            self.status.set_tooltip_text(f'{summary} · Output time {self.timeline.duration:.2f} s' if compact else None)
        else:
            self.status.set_tooltip_text(None)

    def sync_position(self):
        """Playhead, timecodes and frame count only: the cheap part of ``sync`` used while scrubbing a clip."""
        position = self.position
        active = _active_index(self)
        span = self.timeline.spans[active] if active is not None else None
        self.frame_info.set_label(f'Frame {position + 1:,} / {self.timeline.output_frames:,}' if span else
                                  'Selected clip is not exported' if self.timeline else '')
        if self.review and not self._resuming and (position not in self.review.ticks
                                                   or self.owner.active_ref not in self.review.windows):
            self.clear_review()
        if self.timeline and self._zoom > 1 and position != self._last_position and self._drag is None:
            adjustment = self.scroll.get_hadjustment()
            x = self._x(self._to_display(position) + .5, self.area.get_width())
            if not adjustment.get_value() <= x <= adjustment.get_value() + adjustment.get_page_size():
                adjustment.set_value(max(0, x - adjustment.get_page_size() / 2))
        self._last_position = position
        fps = self.timeline.output_fps if self.timeline else 1
        self.timecode.set_label(format_timecode(position, fps))
        self.clip_timecode.set_label(f'Clip {format_timecode(position - span.start_frame, fps)}' if span else '')
        on_marker = bool(span and self._marker_lookup and self._to_display(position) in self._marker_lookup)
        marker_changed = on_marker != self.marker_button.has_css_class('on-marker')
        if marker_changed:
            (self.marker_button.add_css_class if on_marker else self.marker_button.remove_css_class)('on-marker')
            if hasattr(self.owner, '_shortcuts'):
                self.owner._shortcuts.marker_hint(self)
        if marker_changed or on_marker or self._drag is not None:
            self.area.queue_draw()
        self._playhead.queue_draw()

    def fit(self):
        self._zoom_anchor = None
        self._zoom = 1
        self.area.set_size_request(-1, AREA_HEIGHT)
        self.scroll.get_hadjustment().set_value(0)

    def zoom(self, factor):
        if self.timeline is None: return
        adjustment = self.scroll.get_hadjustment()
        width = max(1, self.area.get_width())
        anchor = self._to_display(self.position) / self._total
        screen_x = self._x(anchor * self._total, width) - adjustment.get_value()
        if not 0 <= screen_x <= adjustment.get_page_size():
            screen_x = adjustment.get_page_size() / 2
        zoom = min(64, max(1, self._zoom * factor))
        if zoom == self._zoom: return
        self._zoom = zoom
        new_width = max(1, self.scroll.get_width()) * self._zoom
        self._zoom_anchor = (new_width, anchor, screen_x)
        self.area.set_size_request(round(new_width) if self._zoom > 1 else -1, AREA_HEIGHT)

    def _allocated(self, adjustment):
        if not self.mode_box.get_visible():
            self._delivery_summary(adjustment)
        if self._zoom_anchor is None or self.timeline is None: return
        width, anchor, screen_x = self._zoom_anchor
        if abs(adjustment.get_upper() - width) <= 1:
            self._zoom_anchor = None
            adjustment.set_value(max(0, self._x(anchor * self._total, width) - screen_x))

    def cancel_resume(self, *, reset_mode=True):
        self._resume = None
        self.cancel_buffer.set_visible(False)
        if reset_mode and not self._resuming:
            self.owner._set_play_all(False)

    def seek(self, frame):
        self.cancel_resume()
        if self.timeline is None: return False
        owner = self.owner
        position = self.timeline.locate(max(0, min(int(frame), self.timeline.output_frames - 1)))
        if owner._rendering and not owner._can_seek_during_delivery(position.span.reference, position.source_index):
            return False
        if not owner._finish_crop_entry(): return False
        owner.play_button.set_active(False)
        if owner.active_ref != position.span.reference:
            owner._clear_playback()
            owner._preview_index = position.local_frame
            project = replace(owner._project_from_ui(), active_sequence=position.span.reference)
            # Navigation is transient; the next edit/save captures the active clip without an undo step per tick.
            owner._apply_project(project)
        owner._preview_index = position.local_frame if owner._preview_timing else position.source_index
        # Same clip: a scrub step (picture, labels, playhead); another clip went through _apply_project above.
        getattr(owner, '_scrub_preview', owner._update_preview)()
        return True

    def to_sequence_start(self):
        if self.timeline is None: return False
        span = next((s for s in self.timeline.spans if s.reference == self.owner.active_ref), None)
        return self.seek(span.start_frame) if span else False

    def sections(self):
        """[(first, last)] output frames of each section: every piece of every exported clip, and an end hold."""
        out = []
        for span in self.timeline.spans if self.timeline else ():
            timing = span.timing
            starts = [span.start_frame + timing.source_tick(timing.kept_position(a)) for a, _ in timing.pieces]
            ends = starts[1:] + [span.start_frame + timing.moving_frames]
            out += [(a, b - 1) for a, b in zip(starts, ends) if b > a]
            if span.end_frame > span.start_frame + timing.moving_frames:
                out.append((span.start_frame + timing.moving_frames, span.end_frame - 1))
        return out

    def to_section_start(self):
        """Up: the first frame of the section under the playhead; from there, the previous section's first frame."""
        sections, position = self.sections(), self.position
        current = next((i for i, (a, b) in enumerate(sections) if a <= position <= b), None)
        if current is None: return False
        a = sections[current][0]
        return self.seek(a if position > a or current == 0 else sections[current - 1][0])

    def to_section_end(self):
        """Down: the last frame of the section under the playhead; from there, the next section's last frame."""
        sections, position = self.sections(), self.position
        current = next((i for i, (a, b) in enumerate(sections) if a <= position <= b), None)
        if current is None: return False
        b = sections[current][1]
        return self.seek(b if position < b or current == len(sections) - 1 else sections[current + 1][1])

    def to_start(self):
        return self.seek(0)

    def select(self, clip_id):
        if self.timeline is None: return
        self.seek(self.timeline.frame_for(clip_id, 0))

    def move(self, direction):
        self.cancel_resume()
        if self.timeline is None or self.owner._rendering: return
        if not any(s.reference == self.owner.active_ref for s in self.timeline.spans): return
        if not self.owner._finish_crop_entry(): return
        self.owner.play_button.set_active(False)
        self.owner._move_sequence(self.owner.active_ref, direction)
        self.sync()

    def clear_review(self):
        if self.review is None:
            return
        self.review = None
        self.cancel_resume()
        self.owner.play_button.set_active(False)
        self.loop.remove_css_class('reviewing')
        self.loop_info.set_label('Review loop')
        self.loop.update_property([Gtk.AccessibleProperty.LABEL], ['Review loop'])
        self.loop.set_tooltip_text('Loop part of the output without trimming')
        self.area.queue_draw()
        self.owner._schedule_fill()

    def loop_range(self, mode):
        self.loop.popdown()
        if mode == 'clear':
            self.clear_review()
            return
        if (self.owner._rendering or self.owner._preview_timing is None or not self._active_exported()
                or not self.mode_box.get_visible()):
            self.owner._toast('Choose an included clip on Edit to review a range.')
            return
        markers = None
        if mode == 'markers':
            markers = [c.span.start_frame + f - c.start for c in self.layout if c.span
                       for f in self._marker_frames(c)]
        try:
            review = ReviewRange.select(self.timeline, self.position,
                                        seconds=self.loop_duration.get_value(), markers=markers)
        except ValueError as error:
            self.owner._toast(str(error))
            return
        self.clear_review()
        self.owner._set_play_all(False)
        self.review = review
        if not self.boundary(review.ticks.start) or self._resume is None:
            self.clear_review()
            return
        self.loop.add_css_class('reviewing')
        note = f'Loop · frames {review.ticks.start + 1:,}–{review.ticks.stop:,}'
        self.loop_info.set_label(note)
        self.loop.update_property([Gtk.AccessibleProperty.LABEL], [note])
        self.loop.set_tooltip_text(note)
        self.owner._schedule_fill(1)
        self.area.queue_draw()

    def boundary(self, target=None):
        """Release the old clip before preparing another bounded source cache."""
        if target is None:
            review = getattr(self, 'review', None)
            if not (self.timeline and (review or self.owner._play_all) and len(self.timeline.spans) > 1):
                return False
            position = self.timeline.locate(self.position)
            stop = review.ticks.stop if review else self.timeline.output_frames
            if self.position + 1 < min(position.span.end_frame, stop):
                return False
            target = position.span.end_frame if position.span.end_frame < stop else review.ticks.start if review else 0
        self._resuming = True
        try:
            moved = self.seek(target)
        finally:
            self._resuming = False
        if not moved:
            self.cancel_resume()
            self.owner.play_button.set_active(False)
            return True
        owner = self.owner
        self._resume = (owner._project_from_ui(), owner.active_ref, owner._preview_index,
                        owner.tabs['Timing'].get_active(), owner.framing_tool.get_active_id(),
                        owner.retime_tool.get_active(), owner.deflicker_tool.get_active())
        self.cancel_buffer.set_visible(True)
        GLib.timeout_add(30, self._resume_ready, self._resume)
        return True

    def _resume_ready(self, token):
        owner = self.owner
        if self._resume is not token: return False
        current = (owner._project_from_ui(), owner.active_ref, owner._preview_index,
                   owner.tabs['Timing'].get_active(), owner.framing_tool.get_active_id(),
                   owner.retime_tool.get_active(), owner.deflicker_tool.get_active())
        if current != token or owner._rendering or owner._image_executor is None:
            self.cancel_resume(); return False
        if owner._wants_exposure() and not owner.deflicker_editor.ready:
            if owner.deflicker_editor._failed_key is not None:
                self.cancel_resume(); return False
            return True
        if (owner._playback_closing or owner._playback_building or owner._still_runner
                or getattr(owner, '_still_pending', None) or getattr(owner, '_scrub_waiting', None)):
            return True
        if getattr(owner, 'preview_pixbuf', True) is None:
            self.cancel_resume()
            owner._toast('Playback stopped. The first frame of the next clip is unavailable.')
            return False
        self.cancel_resume(reset_mode=False)
        self._resuming = True
        try: owner.play_button.set_active(True)
        finally: self._resuming = False
        return False

    def _active_exported(self):
        return _active_index(self) is not None

    def _x(self, frame, width):
        """Area x of a display-axis frame; clips span the width inside a PAD inset on each side."""
        return PAD + frame / self._total * max(1, width - 2 * PAD)

    def _to_display(self, frame):
        """Output frame → display frame (excluded clips sit between included ones on the display axis)."""
        clip = self._display_clips.get(self.owner.active_ref)
        if clip and clip.span.start_frame <= frame < clip.span.end_frame:
            return clip.start + frame - clip.span.start_frame
        for clip in self.layout:
            if clip.span is not None and clip.span.start_frame <= frame < clip.span.end_frame:
                return clip.start + frame - clip.span.start_frame
        return frame

    def _display_at(self, x):
        fraction = (x - PAD) / max(1, self.area.get_width() - 2 * PAD)
        return min(self._total - 1, max(0, int(fraction * self._total)))

    def _clip_at(self, display):
        return next((clip for clip in self.layout if display < clip.end), self.layout[-1] if self.layout else None)

    def _frame_at(self, x):
        """Output frame under x; over an excluded clip, the nearest exported frame."""
        display = self._display_at(x)
        clip = self._clip_at(display)
        if clip is None:
            return min(self.timeline.output_frames - 1, display) if self.timeline else 0
        if clip.span is not None:
            return clip.span.start_frame + min(display - clip.start, clip.span.end_frame - clip.span.start_frame - 1)
        best = None
        for other in self.layout:
            if other.span is None: continue
            distance, frame = ((clip.start - other.end, other.span.end_frame - 1) if other.end <= clip.start
                               else (other.start - clip.end, other.span.start_frame))
            if best is None or distance < best[0]: best = (distance, frame)
        return best[1] if best else 0

    def _check_at(self, x, y):
        if not LANE_TOP <= y < LANE_TOP + HEADER: return None
        return next((clip for x0, x1, clip in self._checks if x0 <= x <= x1), None)

    def _frame_count(self, ref):
        sequence = next((s for s in self.owner.sequences if SequenceRef.of(s) == ref), None)
        return sequence.frame_count if sequence is not None else 1

    def _tool(self):
        return getattr(self.owner, '_timeline_tool', 'select') or 'select'

    def sync_tool(self):
        """Mode buttons and the idle cursor follow the timeline tool (Select, Trim or Blade)."""
        for mode, button in self.modes.items():
            if button.get_active() != (mode == self._tool()):
                self._syncing_modes = True
                try: button.set_active(mode == self._tool())
                finally: self._syncing_modes = False
        self._set_cursor(None)
        self.area.queue_draw()

    def _set_cursor(self, name):
        """A tool cursor from cursors.py; None = the current mode's own (Trim, Blade), '' = the plain arrow."""
        from .cursors import cursor
        if name is None: name = {'trim': 'trim', 'blade': 'blade'}.get(self._tool(), '')
        if name != getattr(self, '_cursor_name', None):
            self._cursor_name = name
            self.area.set_cursor(cursor(name) if name else None)

    @staticmethod
    def _edge_frames(clip):
        """Display frame of each edit point of an exported clip: In, the piece boundaries, Out (end of the moving frames)."""
        timing = clip.timing
        return [clip.start + timing.source_tick(timing.kept_position(start)) for start, _ in timing.pieces] + \
               [clip.start + timing.moving_frames]

    def _clip_edges(self, clip, width):
        """x of each edit point of an exported clip (see _edge_frames)."""
        return [self._x(frame, width) for frame in self._edge_frames(clip)]

    def _marker_frames(self, clip):
        """Display frames of the clip's markers that are in the output (a marker on a cut frame is hidden)."""
        timing = clip.timing
        markers = self._project.markers_for(clip.reference) if self._project is not None else ()
        if not markers:
            return []
        moving = timing.moving_frames
        kept = (timing.kept_position(source) for source in markers)
        return [clip.start + tick for k in kept if k is not None and (tick := timing.source_tick(k)) < moving]

    def markers(self):
        """Display frames of every exported clip's markers, in order."""
        return self._markers.copy()

    def _snap_targets(self, playhead=True):
        """Display frames edits snap to: the playhead, markers, every edit point and clip end."""
        targets = set(self._marker_lookup)
        if playhead and self.timeline is not None and self._active_exported():
            targets.add(self._to_display(self.position))
        for clip in self.layout:
            if clip.span is None: continue
            targets.update(self._edge_frames(clip)); targets.add(clip.end)
        return targets

    def _frames_per_px(self):
        return self._total / max(1, self.area.get_width() - 2 * PAD)

    def _snap(self, frame, targets):
        """The nearest target within SNAP_PX of a (fractional) display frame, or None (snapping off: always None)."""
        if not self.snap_button.get_active() or not targets: return None
        best = min(targets, key=lambda t: abs(t - frame))
        return best if abs(best - frame) <= SNAP_PX * self._frames_per_px() else None

    def _snapped_x(self, x, targets):
        """x moved onto the middle of a snapped target frame (so frame lookups land on it); records the snap line."""
        frame = (x - PAD) * self._frames_per_px()
        self._snap_frame = self._snap(frame, targets)
        return x if self._snap_frame is None else self._x(self._snap_frame + .5, self.area.get_width())

    def to_marker(self, direction):
        """Shift+Up/Down: the previous/next marker on the output timeline."""
        if self.timeline is None: return False
        here = self._to_display(self.position)
        frames = [f for f in self.markers() if (f < here if direction < 0 else f > here)]
        if not frames: return False
        target = frames[-1] if direction < 0 else frames[0]
        clip = self._clip_at(target)
        return self.seek(clip.span.start_frame + target - clip.start) if clip is not None and clip.span is not None else False

    def _edit_point(self, x, y):
        """Trim target under the pointer: (kind, clip, index, side) or None.

        Like Resolve's Trim mode: on an inner edit point (±4 px) Roll moves the cut; just beside it Ripple moves
        that side (index = edit point; the clip's In and Out edges ripple). Over a piece, Slip changes the frames it
        shows; over the bottom band (Resolve: the clip name) Slide moves it between its neighbours (index = piece)."""
        if y < LANE_TOP + HEADER or self.timeline is None: return None
        width = self.area.get_width()
        for clip in self.layout:
            if clip.span is None: continue
            edges = self._clip_edges(clip, width)
            last = len(edges) - 1
            for boundary, edge in enumerate(edges):
                dx = x - edge
                if boundary == 0 and -6 <= dx <= 10: return 'ripple', clip, 0, 'in'
                if boundary == last and -10 <= dx <= 6: return 'ripple', clip, last, 'out'
                if 0 < boundary < last:
                    if abs(dx) <= 4: return 'roll', clip, boundary, None
                    if -12 <= dx < -4: return 'ripple', clip, boundary, 'out'
                    if 4 < dx <= 12: return 'ripple', clip, boundary, 'in'
            if edges[0] <= x < edges[-1]:
                piece = next(i for i in range(last) if x < edges[i + 1])
                slide_band = y >= self.area.get_height() - 6 - SLIDE_BAND and 0 < piece < last - 1
                return ('slide' if slide_band else 'slip'), clip, piece, None
        return None

    def _piece_at(self, x):
        """(clip, source frame, piece) under x on an exported clip's moving frames, else None."""
        display = self._display_at(x)
        clip = self._clip_at(display)
        if clip is None or clip.span is None: return None
        local = display - clip.start
        if not 0 <= local < clip.timing.moving_frames: return None   # the end hold has no source frames to cut
        source = clip.timing.source_index(local)
        piece = next((p for p in clip.timing.pieces if p[0] <= source < p[1]), None)
        return (clip, source, piece) if piece else None

    def _hover(self, _controller, x, y):
        self._hover_x = x if x is not None and y is not None and y >= LANE_TOP + HEADER else None
        on_bar = (y is not None and RULER <= y < RULER + 6 and bool(self.layout)
                  and PAD <= x <= self.area.get_width() - PAD)   # the cache bar explains its colours
        tip = BAR_TIP if on_bar else self._hint
        if self.area.get_tooltip_text() != tip: self.area.set_tooltip_text(tip)
        if self._trim_drag is not None: return
        if self._tool() == 'blade' and self._drag is None:
            self._snap_frame = None
            if self._hover_x is not None:
                self._snapped_x(self._hover_x, self._snap_targets())
                if self._snap_frame is not None: self._hover_x = self._x(self._snap_frame, self.area.get_width())
        name = None
        if x is not None and y is not None and y >= LANE_TOP + HEADER and self._tool() == 'trim':
            target = self._edit_point(x, y)
            if target is not None:
                name = 'ripple-' + target[3] if target[0] == 'ripple' else target[0]
        elif x is not None and y is not None and y < LANE_TOP + HEADER:
            name = ''   # ruler and title band: the plain arrow in every mode
        self._set_cursor(name)
        if self._tool() == 'blade': self.area.queue_draw()

    def _begin(self, _gesture, x, y):
        if not self.layout: return
        self.area.grab_focus()
        tool = self._tool()
        if y >= LANE_TOP + HEADER and self.timeline is not None:
            if tool == 'blade':   # cut where clicked; the playhead stays
                self._drag = None
                hit = self._piece_at(self._snapped_x(x, self._snap_targets()))
                self._snap_frame = None
                if hit is not None:
                    from .cuts import split
                    clip, source, _piece = hit
                    if self.owner._edit_clip_timing(clip.reference, lambda s, n: split(s, n, source), f"Cut at frame {source + 1}."):
                        self.selected = None
                return
            target = self._edit_point(x, y) if tool == 'trim' else None
            if target is not None:   # Roll, Ripple, Slip or Slide from the settings at the start of the drag
                kind, clip, boundary, side = target
                frames = self._edge_frames(clip)
                # Snap what moves: the edit point (Roll, Ripple) or both ends of the piece (Slide); Slip moves no edge.
                moving = ((frames[boundary], frames[boundary + 1]) if kind == 'slide' else () if kind == 'slip'
                          else (frames[boundary],))
                # Targets as they are before the drag (the playhead before it jumps to the edit point), minus itself.
                self._trim_snap = (moving, self._snap_targets() - set(moving))
                local = self._display_at(self._clip_edges(clip, self.area.get_width())[boundary] + 1) - clip.start
                frame = clip.span.start_frame + max(0, min(clip.timing.moving_frames - 1, local))
                self.seek(frame)   # the viewer shows the frame at the edit point while trimming
                width = max(1, self.area.get_width() - 2 * PAD)
                self._drag = None
                self._trim_drag = (kind, clip.reference, boundary, side, clip.timing, self._total / width)
                if clip.reference == self.owner.active_ref:   # the trim view shows the frames either side, live
                    self.owner._trim_view_begin(kind, boundary, side, clip.timing.settings)
                return
            if tool == 'select':  # select the piece under the pointer (Delete removes it); the drag scrubs
                hit = self._piece_at(x)
                self.selected = (hit[0].reference, hit[2][0]) if hit else None
                self.area.queue_draw(); self.owner._redraw_viewers()   # the Transform panel follows the selection
        self._pressed_check = self._check_at(x, y)
        if self._pressed_check is not None:  # the Export checkbox toggles on a click, not when a drag starts there
            self._drag = None
            return
        self._drag = (x, y, self._clip_at(self._display_at(x)).reference)
        if not self._reordering(y) and self.timeline is not None: self.seek(self._frame_at(x))

    @staticmethod
    def _reordering(y):
        # Dragging a clip's title band reorders; the ruler and the rest of the lane scrub.
        return LANE_TOP <= y < LANE_TOP + HEADER

    def _trim_edge(self, dx, commit):
        """Roll, Ripple, Slip or Slide by the pointer's travel, always from the settings the drag started with."""
        kind, ref, index, side, timing, frames_per_px = self._trim_drag
        if ref != self.owner.active_ref: return
        from .cuts import ripple, roll, slide, slip
        moved, self._snap_frame = dx * frames_per_px, None
        edges, targets = getattr(self, '_trim_snap', ((), ()))
        snaps = [(t, t - edge) for edge in edges if (t := self._snap(edge + moved, targets)) is not None]
        if snaps:  # the nearest snap wins: the edit point lands exactly on the target frame
            self._snap_frame, moved = min(snaps, key=lambda snap: abs(snap[1] - moved))
        # Output frames moved, converted at this clip's source-per-output rate.
        delta = round(moved * timing.trimmed_count / max(1, timing.moving_frames))
        settings, count = timing.settings, timing.source_count
        try:
            settings = (roll(settings, count, index, delta) if kind == 'roll'
                        else ripple(settings, count, index, side, delta) if kind == 'ripple'
                        # Slip: the content follows the hand, so dragging right shows earlier frames.
                        else slip(settings, count, index, -delta) if kind == 'slip'
                        else slide(settings, count, index, delta))
        except ValueError as error:
            self.owner._toast(str(error)); return
        if (kind in ('slip', 'slide') and delta and settings is timing.settings and not commit
                and not getattr(self, '_trim_told', False)):
            self._trim_told = True   # once per drag: like Resolve's handles, they move into frames cut away
            self.owner._toast(f"Nothing to {kind} into: cut frames next to this piece first (they are its handles).")
        if settings == getattr(self, '_trim_last', None) and not commit: return   # same frame: nothing to redo
        self._trim_last = settings
        self.owner._trim_view_update(settings)
        try: self.owner._set_timing_settings(settings, commit=commit, preview=commit)
        except ValueError as error: self.owner._toast(str(error))

    def delete_selected(self, *, shift=False):
        """Delete (or Backspace) removes the selected piece and the clip closes up (Resolve's ripple delete);
        with nothing selected, Shift+Delete removes the piece at the playhead."""
        if self.selected is not None:
            from .cuts import remove_piece
            ref, start = self.selected
            if self.owner._edit_clip_timing(ref, lambda s, n: remove_piece(s, n, start),
                                            "Removed the selected piece. Undo restores it."):
                self.selected = None
            return True
        if shift:
            self.owner._remove_piece_at_playhead(); return True
        return False

    def _scrub(self, _gesture, dx, _dy):
        if self._trim_drag is not None: return self._trim_edge(dx, False)
        if self._drag is None or self.timeline is None or self._reordering(self._drag[1]): return
        frame = self._frame_at(self._snapped_x(self._drag[0] + dx, self._snap_targets(playhead=False)))
        if frame != self.position: self.seek(frame)

    def _end(self, _gesture, dx, dy):
        if self._trim_drag is not None:
            self._trim_last = None
            self._trim_edge(dx, True); self._trim_drag = None; self._trim_last = None; self._trim_told = False
            self._snap_frame = None
            self.owner._trim_view_end(); self._set_cursor(None); self.sync(); return
        clip, self._pressed_check = getattr(self, '_pressed_check', None), None
        if clip is not None:
            if abs(dx) < 4 and abs(dy) < 4: self.owner._set_sequence_included(clip.reference, not clip.included)
            return
        self._snap_frame = None; self.area.queue_draw()
        if self._drag is None or not self.layout: return
        x, y, ref = self._drag; self._drag = None
        if self._reordering(y) and abs(dx) > 8:
            self.cancel_resume()
            owner = self.owner
            if owner._rendering or not owner._finish_crop_entry(): return
            owner.play_button.set_active(False)
            # Reorder in display order, so a clip can pass excluded ones too.
            project = owner._project_from_ui()
            refs = list(project.display_order)  # offline clips count too, so the drop lands where it was aimed
            target = self._clip_at(self._display_at(x + dx)).reference
            if ref not in refs or target not in refs: return
            owner.history.commit(project.move_sequence_to(ref, refs.index(target)))
            owner._refresh_document_state(); owner._refresh_sequence_order(); self.sync()
        elif self._reordering(y) and self.timeline is not None:
            self.seek(self._frame_at(x + dx))  # a click on the title band; scrubs already seeked

    def _key(self, _controller, key, _code, state):
        if key in (Gdk.KEY_Delete, Gdk.KEY_BackSpace):
            return self.delete_selected(shift=bool(state & Gdk.ModifierType.SHIFT_MASK))
        if key == Gdk.KEY_Escape and self.selected is not None:
            self.selected = None; self.area.queue_draw(); self.owner._redraw_viewers(); return True
        if key == Gdk.KEY_space and self.owner.active_ref is not None:
            clip = next((clip for clip in self.layout if clip.reference == self.owner.active_ref), None)
            if clip is not None: self.owner._set_sequence_included(clip.reference, not clip.included)
            return clip is not None
        if self.timeline is None: return False
        if key in (Gdk.KEY_Up, Gdk.KEY_Down) and state & Gdk.ModifierType.SHIFT_MASK:
            return self.to_marker(-1 if key == Gdk.KEY_Up else 1) or True
        if key in (Gdk.KEY_Up, Gdk.KEY_Down):
            return (self.to_section_start() if key == Gdk.KEY_Up else self.to_section_end()) or True
        values = {Gdk.KEY_Left:self.position-1, Gdk.KEY_Right:self.position+1,
                  Gdk.KEY_Home:0, Gdk.KEY_End:self.timeline.output_frames-1}
        if key not in values: return False
        self.seek(values[key]); return True

    def _text(self, ctx, text, x, y, *, width=None, bold=False, size=None, colour=INK, middle=False):
        """Draw UI-font text (Pango, like the rest of the window) at x with its top (or vertical middle) at y."""
        layout = self.area.create_pango_layout(text)
        font = self.area.get_pango_context().get_font_description().copy()
        if bold: font.set_weight(Pango.Weight.SEMIBOLD)
        if size: font.set_absolute_size(size * Pango.SCALE)
        layout.set_font_description(font)
        if width is not None:
            layout.set_width(max(0, int(width)) * Pango.SCALE); layout.set_ellipsize(Pango.EllipsizeMode.END)
        if middle: y -= layout.get_pixel_size()[1] / 2
        ctx.set_source_rgb(*colour); ctx.move_to(x, y); PangoCairo.show_layout(ctx, layout)
        return layout.get_pixel_size()

    def _badges(self, ctx, settings, frame_count, limit, right, y):
        """Draw 12 px family-coloured correction icons right-aligned in the title band; returns (kinds, left edge)."""
        kinds = edit_kinds(settings, frame_count=frame_count)
        root = self.get_root()
        mono = root is not None and root.has_css_class('icons-mono')
        shown = [kind for kind in EDIT_KINDS if kind in kinds]
        while shown and right - 14 * len(shown) < limit:
            shown.pop()  # keep a minimum of title text
        x = right - 14 * len(shown) + 2
        for kind in shown:
            ctx.save(); ctx.translate(x, y + (HEADER - 12) / 2); ctx.scale(.5, .5)  # 24 px source: crisp on HiDPI
            Gdk.cairo_set_source_pixbuf(ctx, badge_icon(kind, mono), 0, 0); ctx.paint(); ctx.restore()
            x += 14
        return kinds, (right - 14 * len(shown)) if shown else right

    def _cached_bar(self, ctx, clip, x, end, left, right):
        """NLE render bar between ruler and clip: grey without a proxy, amber while the clip's effects are not
        rendered for a frame, green where it scrubs with the full look."""
        render_states = getattr(self.owner, '_render_states', None)
        states = render_states(clip.reference) if render_states else None
        if states is None:   # no render information: proxy-only bar, green where cached
            cache = self.owner._scrub_cached_clip(clip.reference)
            if cache is None: return
            manager = getattr(self.owner, '_scrub_cache', None)
            version, state = ('proxy', id(manager), getattr(manager, 'version', 0)), lambda i: 2 if cache.cached(i) else 0
        else:
            version, state = ('render', states.version), states.state
        # Background jobs change readiness often, without changing where each photo falls.
        key = (clip.reference, clip.timing.clock_key, x, end, left, right)
        memo = getattr(self, '_bar_memo', {})
        previous, columns, runs = memo.get(key, (None, None, None))
        if columns is None:
            frames, columns, px = clip.timing.output_frames, [], max(x, left)
            last = None
            while px < min(end, right):
                local = min(frames - 1, int((px - x) / max(1, end - x) * frames))
                if last != local:
                    columns.append([px, px + 2, clip.timing.source_index(local)])
                    last = local
                else:
                    columns[-1][1] = px + 2
                px += 2
        if previous != version:
            runs = []
            for start, stop, index in columns:
                level = state(index)
                if level:
                    if runs and runs[-1][1] == start and runs[-1][2] == level: runs[-1][1] = stop
                    else: runs.append([start, stop, level])
            if len(memo) > 64: memo.clear()
            memo[key] = version, columns, runs
            self._bar_memo = memo
        ctx.save(); ctx.reset_clip()
        y = RULER + 2
        ctx.set_source_rgb(*LINE); ctx.rectangle(x, y, end - x, 2); ctx.fill()
        for colour, wanted in ((AMBER, 1), (SUCCESS, 2)):
            ctx.set_source_rgb(*colour)
            for start, stop, level in runs:
                if level == wanted: ctx.rectangle(start, y, stop - start, 2)
            ctx.fill()
        ctx.restore()

    def _export_check(self, ctx, clip, x, end, top):
        """Draw the clip's Export checkbox (with its label when there is room); returns the free right edge."""
        labelled = end - x >= 140
        if end - x < 48: return end - 6
        box_x = end - (65 if labelled else 20)
        y = top + (HEADER - 12) / 2
        self._checks.append((box_x - 4, end - 2, clip))
        self._rounded(ctx, box_x, y, 12, 12, 2)
        if clip.included:
            ctx.set_source_rgb(*SELECTION); ctx.fill()
            ctx.set_source_rgb(*PANEL); ctx.set_line_width(1.6)
            ctx.move_to(box_x + 3, y + 6.2); ctx.line_to(box_x + 5.2, y + 8.4); ctx.line_to(box_x + 9.2, y + 3.8); ctx.stroke()
        else:
            ctx.set_source_rgb(*MUTED); ctx.set_line_width(1.2); ctx.stroke()
        if labelled:
            self._text(ctx, 'Export', box_x + 17, top + HEADER / 2, size=11, bold=True,
                       colour=MUTED if clip.included else DIM, middle=True)
        return box_x - 6

    def _ruler(self, ctx, fps, width, left, right):
        """Output timecode over exported clips only; excluded clips add no output time, so they get no ticks."""
        ctx.set_line_width(1)
        scale = max(1, width - 2 * PAD) / self._total
        step = ruler_step(scale, fps)
        subs = 5 if step % 5 == 0 else 2 if step % 2 == 0 else 1
        minor = step / subs
        last_label = -1e9
        for clip in self.layout or ():
            span = clip.span
            if span is None: continue
            x0, x1 = self._x(clip.start, width), self._x(clip.end, width)
            if x1 < left or x0 > right: continue
            visible = span.start_frame + max(0, (left - x0) / scale)
            tick = int(-(-visible // step) * step)
            last = span.end_frame if clip is self.layout[-1] or span.end_frame == self.timeline.output_frames else span.end_frame - 1
            while tick <= last:
                x = self._x(clip.start + tick - span.start_frame, width)
                if x > right: break
                for sub in range(subs if minor * scale >= 6 else 1):
                    if tick + sub * minor > last: break
                    tx = round(self._x(clip.start + tick + sub * minor - span.start_frame, width)) + .5
                    ctx.set_source_rgb(*(LINE if sub else LINE_STRONG))
                    ctx.move_to(tx, RULER); ctx.line_to(tx, RULER - (6 if sub else 10)); ctx.stroke()
                if x - last_label >= 90 and x + 80 < width:  # no overlapping or clipped labels
                    self._text(ctx, format_timecode(tick, fps), round(x) + 4, 2, size=11, colour=MUTED)
                    last_label = x
                tick += step
        ctx.set_source_rgb(*LINE); ctx.move_to(left, RULER - .5); ctx.line_to(right, RULER - .5); ctx.stroke()

    @staticmethod
    def _hatch(ctx, x, y, w, h):
        if w <= 0: return
        ctx.save(); ctx.rectangle(x, y, w, h); ctx.clip()
        ctx.set_source_rgba(0, 0, 0, .33); ctx.paint()
        ctx.set_source_rgba(0, 0, 0, .6); ctx.set_line_width(2.8)  # prototype: 135° stripes, 4 px dark / 4 px lighter
        for offset in range(int(-h), int(w) + 8, 8):
            ctx.move_to(x + offset, y + h); ctx.line_to(x + offset + h, y)
        ctx.stroke(); ctx.restore()

    @staticmethod
    def _rounded(ctx, x, y, w, h, r=4):
        r = min(r, w / 2, h / 2)
        ctx.new_sub_path()
        ctx.arc(x + w - r, y + r, r, -1.5708, 0); ctx.arc(x + w - r, y + h - r, r, 0, 1.5708)
        ctx.arc(x + r, y + h - r, r, 1.5708, 3.1416); ctx.arc(x + r, y + r, r, 3.1416, 4.7124)
        ctx.close_path()

    def _tile_surface(self, pixbuf, width, height):
        """Pixbuf → cairo surface once per tile size, not on every playback redraw (bounded to 96 tiles)."""
        key = (id(pixbuf), width, height)
        surface = self._tiles.get(key)
        if surface is None or surface[0] is not pixbuf:
            image = cairo.ImageSurface(cairo.FORMAT_RGB24, width, height)
            self.owner._draw_thumbnail(cairo.Context(image), width, height, pixbuf)
            surface = self._tiles[key] = (pixbuf, image)
            while len(self._tiles) > 96: self._tiles.pop(next(iter(self._tiles)))
        return surface[1]

    def _forget_requests(self):
        """Drop this area's queued thumbnail requests so only the current draw's tiles stay wanted."""
        pending = self.owner._thumbnail_pending
        for path, areas in list(pending.items()):
            areas.discard(self.area)
            if not areas: del pending[path]

    def _filmstrip(self, ctx, clip, x, end, top, height, left, right):
        """Tile thumbnails across the clip, each showing the source frame under its centre (bounded thumbnail cache)."""
        if height < 8: return
        tile = max(24, round(height * 3 / 2))
        owner = self.owner
        # Filmstrips are decoration: never queue decodes ahead of playback or a clip change.
        busy = owner._playing or owner._playback_building or self._resume is not None
        start = x
        while start < end:
            if start + tile >= left and start <= right:
                centre = min(end - 1, start + tile / 2)
                frames = clip.timing.output_frames
                local = min(frames - 1, max(0, int((centre - x) / max(1, end - x) * frames)))
                path = clip.sequence.frames[clip.timing.source_index(local)]
                if path in owner._thumbnail_cache:
                    owner._thumbnail_cache.move_to_end(path)  # tiles on screen are recent, not first to evict
                    pixbuf = owner._thumbnail_cache[path][0]
                else:
                    pixbuf = None if busy else owner._get_thumbnail(self.area, path, tooltip=False)
                ctx.save(); ctx.rectangle(start, top, min(tile, end - start), height); ctx.clip()
                if pixbuf is None:
                    ctx.set_source_rgb(*CLIP); ctx.paint()
                else:
                    ctx.set_source_surface(self._tile_surface(pixbuf, tile, height), start, top); ctx.paint()
                ctx.restore()
            start += tile

    def _pieces(self, ctx, clip, width, top, bottom, active):
        """Cut points (amber, where removed frames were) and blade cuts that remove nothing (white) inside a
        clip, over the selected piece's outline (the one Delete removes)."""
        timing = clip.timing
        pieces = getattr(timing, 'pieces', ())
        selected = self.selected if self.selected is not None and self.selected[0] == clip.reference else None
        if len(pieces) < 2 and selected is None: return
        edges = self._clip_edges(clip, width)
        from .timeline import overridden_pieces
        for index in overridden_pieces(timing.settings):   # a piece with its own Transform: a frame-tool dot
            if index < len(edges) - 1 and edges[index + 1] - edges[index] > 12:
                ctx.set_source_rgba(*PANEL, .9); ctx.arc(edges[index] + 8, top + 8, 4.5, 0, 6.2832); ctx.fill()
                ctx.set_source_rgb(*FRAME_TOOL); ctx.arc(edges[index] + 8, top + 8, 3, 0, 6.2832); ctx.fill()
        index = next((i for i, piece in enumerate(pieces) if selected and piece[0] == selected[1]), None)
        if index is not None:
            ctx.set_source_rgba(*SELECTION, .18)
            ctx.rectangle(edges[index], top, edges[index + 1] - edges[index], bottom - top); ctx.fill()
            ctx.set_source_rgb(*SELECTION); ctx.set_line_width(2)
            ctx.rectangle(edges[index] + 1, top + 1, max(2, edges[index + 1] - edges[index] - 2), bottom - top - 2)
            ctx.stroke()
        for index in range(1, len(pieces)):
            cut = pieces[index - 1][1] != pieces[index][0]
            x = round(edges[index]) + (0 if cut else .5)
            if cut:  # a dark edge keeps the amber line readable over bright frames
                ctx.set_source_rgba(*PANEL, .9); ctx.set_line_width(4)
                ctx.move_to(x, top); ctx.line_to(x, bottom); ctx.stroke()
            ctx.set_source_rgba(*(AMBER if cut else INK), 1 if cut else .7)
            ctx.set_line_width(2 if cut else 1)
            ctx.move_to(x, top); ctx.line_to(x, bottom); ctx.stroke()
            if cut:  # a small notch marks a removed portion
                ctx.move_to(x - 4, top); ctx.line_to(x + 4, top); ctx.line_to(x, top + 5); ctx.close_path(); ctx.fill()

    def _draw(self, _area, ctx, width, height):
        ctx.set_source_rgb(*PANEL); ctx.paint()
        self._checks = []
        if not self.layout: return
        adjustment = self.scroll.get_hadjustment()
        left, right = adjustment.get_value(), adjustment.get_value() + self.scroll.get_width()
        self._forget_requests()
        self._ruler(ctx, self.timeline.output_fps if self.timeline else 1, width, left, right)
        top, bottom = LANE_TOP, height - 6
        ctx.set_source_rgb(*LINE); ctx.move_to(left, height - .5); ctx.line_to(right, height - .5); ctx.stroke()
        for clip in self.layout:
            x, end = self._x(clip.start, width) + 1, self._x(clip.end, width) - 1
            end = max(end, x + 3)  # a short clip in a long project stays visible and selectable
            if end < left or x > right: continue
            active = clip.reference == self.owner.active_ref
            timing, sequence = clip.timing, clip.sequence
            ctx.save()
            self._rounded(ctx, x, top, end - x, bottom - top); ctx.clip()
            ctx.set_source_rgb(*CLIP); ctx.paint()
            film_top = top + HEADER
            self._filmstrip(ctx, clip, x, end, film_top, bottom - film_top, left, right)
            if not clip.included:  # excluded: stays in place with a faded filmstrip (prototype .clip.excluded)
                ctx.set_source_rgba(*PANEL, .65); ctx.rectangle(x, film_top, end - x, bottom - film_top); ctx.fill()
            ctx.set_source_rgb(*(SELECTION_BG if active else PANEL_2)); ctx.rectangle(x, top, end - x, HEADER); ctx.fill()
            settings = timing.settings
            hold = self._x(clip.start + timing.moving_frames, width)
            # Trimmed source frames are not in the output, so the trimmed edge gets a hatched notch.
            notch = min(10, (end - x) / 4)
            if settings.trim_start: self._hatch(ctx, x, film_top, notch, bottom - film_top)
            if timing.last_source < sequence.frame_count - 1:
                self._hatch(ctx, min(end, hold) - notch, film_top, notch, bottom - film_top)
            if end > hold:  # hold frames are part of the output: a 4 px amber bar
                ctx.set_source_rgb(*AMBER); ctx.rectangle(hold, bottom - 4, end - hold, 4); ctx.fill()
            self._cached_bar(ctx, clip, x, end, left, right)
            if self.review and (ticks := self.review.windows.get(clip.reference)):
                start_x, end_x = (self._x(clip.start + f, width) for f in (ticks.start, ticks.stop))
                ctx.set_source_rgba(*SELECTION, .19)
                ctx.rectangle(start_x, film_top, end_x - start_x, bottom - film_top); ctx.fill()
                ctx.set_source_rgb(*SELECTION)
                ctx.rectangle(start_x, film_top, end_x - start_x, 3); ctx.fill()
            self._pieces(ctx, clip, width, film_top, bottom, active)
            right_edge = self._export_check(ctx, clip, x, end, top)
            # Title: inset past a frame-0 playhead marker so it never covers text.
            text_x = x + 8
            badges, badge_x = self._badges(ctx, settings, sequence.frame_count, text_x + 40, right_edge, top)
            speed = f' · {settings.retime_speed:g}×' if 'retime' in badges and settings.retime_speed != 1 else ''
            name_w = badge_x - 6 - text_x
            if name_w > 8:
                self._text(ctx, f'{self.owner._edit_name(sequence)}{speed}', text_x, top + HEADER / 2, width=name_w,
                           bold=True, size=12, colour=INK if active and clip.included else MUTED if clip.included else DIM,
                           middle=True)
            ctx.restore()
            # Edge: hairline for every clip, a 2 px inset Selection Blue outline for the selected one.
            if active:
                ctx.set_source_rgb(*SELECTION); ctx.set_line_width(2)
                self._rounded(ctx, x + 1, top + 1, end - x - 2, bottom - top - 2, 3); ctx.stroke()
            else:
                ctx.set_source_rgba(1, 1, 1, .07); ctx.set_line_width(1)
                self._rounded(ctx, x + .5, top + .5, end - x - 1, bottom - top - 1); ctx.stroke()
        marked = self._to_display(self.position) if self._markers and self._active_exported() else None
        for frame in self._markers:   # a tag in the ruler and a faint line through the clips
            mx = round(self._x(frame + .5, width)) + .5   # mid-frame, like the playhead, so they line up
            if not left - 6 <= mx <= right + 6: continue
            ctx.set_source_rgba(*MARKER, .55); ctx.set_line_width(1)
            ctx.move_to(mx, RULER); ctx.line_to(mx, bottom); ctx.stroke()
            here = frame == marked
            if here:   # the playhead sits on it: a brighter line and an outlined tag
                ctx.set_source_rgb(*MARKER); ctx.set_line_width(2); ctx.move_to(mx, RULER); ctx.line_to(mx, bottom); ctx.stroke()
            ctx.set_source_rgb(*MARKER)
            half = 8 if here else 5  # show the marked frame on both sides of the playhead
            ctx.move_to(mx - half, TAG_TOP + 1); ctx.line_to(mx + half, TAG_TOP + 1)
            ctx.line_to(mx + half, RULER - 5); ctx.line_to(mx, RULER - 1)
            ctx.line_to(mx - half, RULER - 5); ctx.close_path()
            if here: ctx.fill_preserve(); ctx.set_source_rgb(*INK); ctx.set_line_width(1.2); ctx.stroke()
            else: ctx.fill()
        if self._snap_frame is not None:   # the snapped-to target, as Resolve highlights the snap point
            sx = round(self._x(self._snap_frame, width)) + .5
            ctx.set_source_rgba(*INK, .95); ctx.set_line_width(1)
            ctx.move_to(sx, TAG_TOP); ctx.line_to(sx, height); ctx.stroke()
        if self._tool() == 'blade' and self._hover_x is not None:
            ctx.set_source_rgba(*INK, .8); ctx.set_line_width(1); ctx.set_dash([4, 3])
            ctx.move_to(round(self._hover_x) + .5, LANE_TOP); ctx.line_to(round(self._hover_x) + .5, bottom); ctx.stroke()
            ctx.set_dash([])

    def _draw_playhead(self, _area, ctx, width, height):
        if self.timeline is None or not self.layout or not self._active_exported(): return
        height = min(height, self.area.get_height())
        x = self._x(self._to_display(self.position) + .5, self.area.get_width())
        x -= self.scroll.get_hadjustment().get_value()
        if x < -6 or x > width + 6: return
        ctx.set_source_rgb(*PLAYHEAD); ctx.set_line_width(1.5)
        ctx.move_to(x, RULER - 1); ctx.line_to(x, height); ctx.stroke()
        ctx.move_to(x - 5, TAG_TOP); ctx.line_to(x + 5, TAG_TOP)
        ctx.line_to(x + 5, RULER - 5); ctx.line_to(x, RULER); ctx.line_to(x - 5, RULER - 5)
        ctx.close_path(); ctx.fill()
