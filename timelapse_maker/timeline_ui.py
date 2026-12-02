"""Output-clock clip navigation; source and effect editors retain local coordinates."""
from dataclasses import replace

from gi.repository import Gdk, GLib, Gtk

from .operations import project_timeline
from .timeline import EDIT_KINDS, edit_kinds

BADGES = {'lens': 'Lens', 'crop': 'Crop', 'straighten': 'Level', 'pan_zoom': 'Pan', 'warp': 'Warp',
          'trim': 'Trim', 'retime': 'Speed', 'deflicker': 'Deflicker'}


class TimelineEditor(Gtk.Box):
    def __init__(self, owner):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=4)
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
        header = Gtk.Box(spacing=6)
        self.transport = Gtk.Box(spacing=6)
        header.append(self.transport)
        self.caption = Gtk.Label(xalign=0, hexpand=True, ellipsize=3)
        header.append(self.caption)
        self.cancel_buffer = Gtk.Button(label='Cancel buffering', visible=False)
        self.cancel_buffer.connect('clicked', lambda *_: self.cancel_resume())
        header.append(self.cancel_buffer)
        self.earlier = Gtk.Button(icon_name='go-previous-symbolic', tooltip_text='Move whole clip earlier')
        self.later = Gtk.Button(icon_name='go-next-symbolic', tooltip_text='Move whole clip later')
        for button, direction in ((self.earlier, -1), (self.later, 1)):
            button.connect('clicked', lambda _, d=direction: self.move(d)); header.append(button)
        for label, factor in (('−', .5), ('+', 2), ('Fit all', 0)):
            button = Gtk.Button(label=label, tooltip_text='Fit output timeline' if not factor else 'Zoom around playhead')
            button.connect('clicked', lambda _, f=factor: self.zoom(f) if f else self.fit())
            header.append(button)
        self.append(header)
        self.area = Gtk.DrawingArea(height_request=44, hexpand=True, focusable=True,
            tooltip_text='Click to seek. Drag the clip title to reorder. Arrow keys step; Home/End seek.')
        self.area.update_property([Gtk.AccessibleProperty.LABEL], ['Output timeline'])
        self.area.set_draw_func(self._draw)
        gesture = Gtk.GestureDrag(button=1)
        gesture.connect('drag-begin', self._begin)
        gesture.connect('drag-end', self._end)
        self.area.add_controller(gesture)
        keys = Gtk.EventControllerKey()
        keys.connect('key-pressed', self._key)
        self.area.add_controller(keys)
        self.scroll = Gtk.ScrolledWindow(child=self.area, height_request=60,
            vscrollbar_policy=Gtk.PolicyType.NEVER, hscrollbar_policy=Gtk.PolicyType.AUTOMATIC)
        self.scroll.get_hadjustment().connect("changed", self._allocated)
        self.append(self.scroll)

    @property
    def position(self):
        if self.timeline is None: return 0
        for span in self.timeline.spans:
            if span.reference == self.owner.active_ref:
                local = min(self.owner._preview_index, span.timing.output_frames - 1)
                if self.owner._preview_timing is None:
                    # Source browsing converts to the first output tick reaching this source.
                    lo, hi = 0, span.timing.moving_frames - 1
                    while lo < hi:
                        mid = (lo + hi) // 2
                        if span.timing.source_index(mid) < self.owner._preview_index: lo = mid + 1
                        else: hi = mid
                    local = lo
                return span.start_frame + max(0, local)
        return 0

    def sync(self):
        project = self.owner._project_from_ui()
        if project != self._project or self._catalog is not self.owner.sequences:
            self._project = project
            self._catalog = self.owner.sequences
            try:
                self.timeline = project_timeline(project, self.owner.sequences)
            except ValueError as error:
                self.timeline = None
                self.caption.set_label(str(error))
        if self.timeline is not None:
            self.caption.set_label(f'{len(self.timeline.spans)} clips · '
                f'{self.position + 1:,} / {self.timeline.output_frames:,} frames · {self.timeline.duration:.2f} s')
        active = next((i for i,s in enumerate(self.timeline.spans) if s.reference == self.owner.active_ref), None) if self.timeline else None
        enabled = not self.owner._rendering and active is not None
        self.earlier.set_sensitive(enabled and active > 0)
        self.later.set_sensitive(enabled and active + 1 < len(self.timeline.spans))
        position = self.position
        if self.timeline and self._zoom > 1 and position != self._last_position:
            adjustment = self.scroll.get_hadjustment()
            x = (position + .5) / self.timeline.output_frames * self.area.get_width()
            if not adjustment.get_value() <= x <= adjustment.get_value() + adjustment.get_page_size():
                adjustment.set_value(max(0, x - adjustment.get_page_size() / 2))
        self._last_position = position
        self.area.queue_draw()

    def fit(self):
        self._zoom_anchor = None
        self._zoom = 1
        self.area.set_size_request(-1, 44)
        self.scroll.get_hadjustment().set_value(0)

    def zoom(self, factor):
        if self.timeline is None: return
        adjustment = self.scroll.get_hadjustment()
        width = max(1, self.area.get_width())
        anchor = self.position / max(1, self.timeline.output_frames)
        screen_x = anchor * width - adjustment.get_value()
        if not 0 <= screen_x <= adjustment.get_page_size():
            screen_x = adjustment.get_page_size() / 2
        self._zoom = min(64, max(1, self._zoom * factor))
        new_width = max(1, self.scroll.get_width()) * self._zoom
        self._zoom_anchor = (new_width, anchor, screen_x)
        self.area.set_size_request(round(new_width) if self._zoom > 1 else -1, 44)

    def _allocated(self, adjustment):
        if self._zoom_anchor is None: return
        width, anchor, screen_x = self._zoom_anchor
        if abs(adjustment.get_upper() - width) <= 1:
            self._zoom_anchor = None
            adjustment.set_value(max(0, anchor * width - screen_x))

    def cancel_resume(self, *, reset_mode=True):
        self._resume = None
        self.cancel_buffer.set_visible(False)
        if reset_mode and not self._resuming:
            self.owner._set_play_all(False)

    def seek(self, frame):
        self.cancel_resume()
        if self.timeline is None or self.owner._rendering: return False
        if not self.owner._finish_crop_entry(): return False
        position = self.timeline.locate(max(0, min(int(frame), self.timeline.output_frames - 1)))
        owner = self.owner
        owner.play_button.set_active(False)
        if owner.active_ref != position.span.reference:
            owner._clear_playback()
            owner._preview_index = position.local_frame
            project = replace(owner._project_from_ui(), active_sequence=position.span.reference)
            # Navigation is transient; the next edit/save captures the active clip without an undo step per tick.
            owner._apply_project(project)
        owner._preview_index = position.local_frame if owner._preview_timing else position.source_index
        owner._update_preview()
        return True

    def to_sequence_start(self):
        if self.timeline is None: return False
        span = next((s for s in self.timeline.spans if s.reference == self.owner.active_ref), None)
        return self.seek(span.start_frame) if span else False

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

    def boundary(self):
        """Release the old clip before preparing another bounded source cache."""
        if not (self.timeline and self.owner._play_all and len(self.timeline.spans) > 1): return False
        position = self.timeline.locate(self.position)
        if position.local_frame + 1 < position.span.timing.output_frames: return False
        self._resuming = True
        try:
            moved = self.seek(position.span.end_frame % self.timeline.output_frames)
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
        if owner._playback_closing or owner._playback_building or owner._still_runner:
            return True
        self.cancel_resume(reset_mode=False)
        self._resuming = True
        try: owner.play_button.set_active(True)
        finally: self._resuming = False
        return False

    def _frame_at(self, x):
        return min(self.timeline.output_frames - 1, max(0, int(x / max(1, self.area.get_width()) * self.timeline.output_frames)))

    def _begin(self, _gesture, x, y):
        if self.timeline is None: return
        self.area.grab_focus()
        self._drag = (x, y, self.timeline.locate(self._frame_at(x)).span.clip_id)

    def _end(self, _gesture, dx, dy):
        if self._drag is None or self.timeline is None: return
        x, y, clip_id = self._drag; self._drag = None
        if y < 28 and abs(dx) > 8:
            self.cancel_resume()
            owner = self.owner
            if owner._rendering or not owner._finish_crop_entry(): return
            owner.play_button.set_active(False)
            spans = self.timeline.spans
            source = next(i for i,s in enumerate(spans) if s.clip_id == clip_id)
            target_id = self.timeline.locate(self._frame_at(x + dx)).span.clip_id
            target = next(i for i,s in enumerate(spans) if s.clip_id == target_id)
            project = owner._project_from_ui()
            for _ in range(abs(target - source)):
                project = project.move_sequence(spans[source].reference, 1 if target > source else -1)
            owner.history.commit(project)
            owner._refresh_document_state(); owner._refresh_sequence_order(); self.sync()
        else:
            self.seek(self._frame_at(x + dx))

    def _key(self, _controller, key, _code, _state):
        if self.timeline is None: return False
        values = {Gdk.KEY_Left:self.position-1, Gdk.KEY_Right:self.position+1,
                  Gdk.KEY_Home:0, Gdk.KEY_End:self.timeline.output_frames-1}
        if key not in values: return False
        self.seek(values[key]); return True

    def _badges(self, ctx, settings, frame_count, limit, right):
        """Draw edit pills right-aligned in the bottom row; returns (kinds, left edge)."""
        kinds = edit_kinds(settings, frame_count=frame_count)
        ctx.set_font_size(9)
        pills = [(kind, ctx.text_extents(BADGES[kind]).x_advance + 10) for kind in EDIT_KINDS if kind in kinds]
        # Drop trailing pills until the row fits beside a minimum of subtitle text.
        while pills and right - sum(w + 3 for _, w in pills) < limit:
            pills.pop()
        x = right - sum(w + 3 for _, w in pills) + 3
        left = x if pills else right
        for kind, w in pills:
            ctx.set_source_rgb(.208, .255, .184)  # #35412f
            ctx.new_sub_path(); ctx.arc(x + 6, 35, 6, 1.5708, 4.7124); ctx.arc(x + w - 6, 35, 6, -1.5708, 1.5708)
            ctx.close_path(); ctx.fill()
            ctx.set_source_rgb(.784, .937, .588)  # #c8ef96
            ctx.move_to(x + 5, 38); ctx.show_text(BADGES[kind])
            x += w + 3
        return kinds, left

    def _draw(self, _area, ctx, width, height):
        ctx.set_source_rgb(.10, .12, .12); ctx.paint()
        if self.timeline is None: return
        scale = width / max(1, self.timeline.output_frames)
        adjustment = self.scroll.get_hadjustment()
        left, right = adjustment.get_value(), adjustment.get_value() + self.scroll.get_width()
        for index, span in enumerate(self.timeline.spans):
            x, end = span.start_frame * scale, span.end_frame * scale
            if end < left or x > right: continue
            active = span.reference == self.owner.active_ref
            ctx.set_source_rgb(*((.28,.36,.24) if active else (.18,.23,.22)))
            ctx.rectangle(x+1, 2, max(0,end-x-2), height-4); ctx.fill()
            hold = (span.start_frame + span.timing.moving_frames) * scale
            ctx.set_source_rgba(.77,.93,.57,.22)
            ctx.rectangle(hold, 25, end-hold, height-27); ctx.fill()
            # Inset past a frame-0 playhead (half a frame plus its stroke) so it never covers text.
            text_x = x + max(8, .5 * scale + 6)
            settings = span.timing.settings
            badges, badge_x = self._badges(ctx, settings, span.sequence.frame_count, text_x + 40, end - 6)
            ctx.save(); ctx.rectangle(text_x, 0, max(0, end - 6 - text_x), height); ctx.clip()
            ctx.set_source_rgb(.86,.9,.86); ctx.set_font_size(12)
            ctx.move_to(text_x, 19); ctx.show_text(f'{index+1}. {span.sequence.frames[0].stem}')
            ctx.restore()
            ctx.save(); ctx.rectangle(text_x, 0, max(0, badge_x - 4 - text_x), height); ctx.clip()
            speed = f' · {settings.retime_speed:g}×' if 'retime' in badges and settings.retime_speed != 1 else ''
            ctx.set_source_rgb(.86,.9,.86); ctx.set_font_size(10); ctx.move_to(text_x, 38)
            ctx.show_text(f'{span.timing.duration:.2f} s · {span.timing.output_frames - span.timing.moving_frames} held{speed}')
            ctx.restore()
        x = (self.position + .5) * scale
        ctx.set_source_rgb(.77,.93,.57); ctx.set_line_width(2)
        ctx.move_to(x, 0); ctx.line_to(x, height); ctx.stroke()
