"""Bounded output-clock navigation over whole sequences and their end holds."""
from bisect import bisect_right
from dataclasses import dataclass, field, replace

from .engine import Sequence, TimingMap
from .project import Project, SequenceRef


# Inspector row order: frame family, then time family (docs/CLEANUP_TOOLS.md). Spots heals the source raster and
# Stabilize shifts the source before the other geometry, so they lead the frame family.
EDIT_KINDS = ('spots', 'stabilize', 'lens', 'crop', 'straighten', 'transform', 'pan_zoom', 'warp',
              'trim', 'retime', 'deflicker', 'ramp', 'color_drift', 'denoise')


def _neutral(position, zoom, rotation, flip_h, flip_v) -> bool:
    # Zoom to fill only compensates a rotation, so it is neutral on its own.
    return tuple(position) == (0, 0) and tuple(zoom) == (1, 1) and not rotation and not flip_h and not flip_v


def overridden_pieces(settings) -> frozenset[int]:
    """Piece indices with their own Transform values (overrides only apply while Transform is enabled)."""
    return frozenset(piece[0] for piece in settings.transform_pieces) if settings.transform_enabled else frozenset()


def edit_kinds(settings, *, frame_count: int | None = None, size: tuple[int, int] | None = None) -> frozenset[str]:
    """Edits on RenderSettings that change output versus defaults.

    Without ``frame_count`` an explicit trim end counts as a trim; without ``size``
    any enabled crop rectangle counts as a crop.
    """
    s, kinds = settings, set()
    if s.lens_profile is not None or (s.lens_manual_enabled and s.lens_manual_amount):
        kinds.add('lens')
    if s.crop_enabled and s.crop_width and s.crop_height and (
            size is None or (s.crop_x, s.crop_y, s.crop_width, s.crop_height) != (0, 0, *size)):
        kinds.add('crop')
    if s.straighten_enabled and (s.straighten_mode != 'rotation' or s.straighten_angle):
        kinds.add('straighten')
    if s.transform_enabled and (not _neutral(s.transform_position, s.transform_zoom, s.transform_rotation,
                                             s.transform_flip_horizontal, s.transform_flip_vertical)
                                or any(not _neutral(p[1:3], p[3:5], *p[5:8]) for p in s.transform_pieces)):
        kinds.add('transform')
    if s.pan_zoom_enabled:
        kinds.add('pan_zoom')
    if s.warp_enabled and s.warp_influence and s.warp_points:
        kinds.add('warp')
    if s.trim_start or s.trim_cuts or s.hold_seconds > 0 or (
            s.trim_end is not None and (frame_count is None or s.trim_end < frame_count - 1)):
        kinds.add('trim')
    if s.retime_enabled and (s.retime_preset != 'linear' or s.retime_speed != 1.0 or s.retime_nodes):
        kinds.add('retime')
    if s.deflicker_enabled and s.deflicker_strength > 0:
        kinds.add('deflicker')
    if s.ramp_enabled:
        kinds.add('ramp')
    if s.color_drift_enabled and s.color_drift_strength > 0:
        kinds.add('color_drift')
    if s.spots_enabled and s.spots:
        kinds.add('spots')
    if s.stabilize_enabled:
        kinds.add('stabilize')
    if s.denoise_enabled and s.denoise_strength > 0:
        kinds.add('denoise')
    return frozenset(kinds)


@dataclass(frozen=True)
class TimelineSpan:
    clip_id: str
    reference: SequenceRef
    sequence: Sequence
    timing: TimingMap
    start_frame: int
    end_frame: int


@dataclass(frozen=True)
class TimelineFrame:
    span: TimelineSpan
    local_frame: int
    source_index: int
    hold: bool


@dataclass(frozen=True)
class Timeline:
    spans: tuple[TimelineSpan, ...]
    output_fps: float
    _ends: tuple[int, ...] = field(init=False, repr=False)

    def __post_init__(self):
        object.__setattr__(self, "_ends", tuple(span.end_frame for span in self.spans))

    @property
    def output_frames(self) -> int:
        return self._ends[-1]

    @property
    def duration(self) -> float:
        return self.output_frames / self.output_fps

    def locate(self, frame: int) -> TimelineFrame:
        if type(frame) is not int or not 0 <= frame < self.output_frames:
            raise ValueError("Output frame is outside the timeline.")
        span = self.spans[bisect_right(self._ends, frame)]
        local = frame - span.start_frame
        return TimelineFrame(span, local, span.timing.source_index(local),
                             local >= span.timing.moving_frames)

    def frame_for(self, clip_id: str, local_frame: int) -> int:
        for span in self.spans:
            if span.clip_id == clip_id:
                if type(local_frame) is not int or not 0 <= local_frame < span.timing.output_frames:
                    raise ValueError("Output frame is outside the clip timeline.")
                return span.start_frame + local_frame
        raise ValueError("Clip is not included in this timeline.")


@dataclass(frozen=True)
class ReviewRange:
    """Transient output ticks. A range is half-open, even across a hold or clip boundary."""
    ticks: range
    windows: dict[SequenceRef, range]

    @classmethod
    def select(cls, timeline, position, *, seconds=3, markers=None):
        if markers is not None:
            ticks = sorted(set(markers))
            if len(ticks) < 2:
                raise ValueError('Set two markers on included frames to loop between them.')
            i = min(len(ticks) - 1, max(1, bisect_right(ticks, position)))
            start, end = ticks[i - 1], ticks[i] + 1
        else:
            width = min(timeline.output_frames, max(1, round(timeline.output_fps * seconds)))
            start = min(timeline.output_frames - width, max(0, position - width // 2))
            end = start + width
        windows = {s.reference: range(max(0, start - s.start_frame), min(end, s.end_frame) - s.start_frame)
                   for s in timeline.spans if s.end_frame > start and s.start_frame < end}
        return cls(range(start, end), windows)


def build_timeline(project: Project, sequences, *, clip_id: str | None = None) -> Timeline:
    """Build all checked clips in saved order, or one explicitly checked clip.

    Catalog membership supplies availability; this operation does not read media
    or qualify the common export canvas. Frames and exclusive boundaries are zero-based.
    """
    selected = project.selected_sequences
    identities = {clip.reference: clip.id for clip in project.clips}
    if clip_id is not None:
        if not isinstance(clip_id, str):
            raise ValueError("Clip identifier must be a string.")
        selected = tuple(ref for ref in selected if identities.get(ref) == clip_id)
        if not selected:
            raise ValueError("Clip must be checked to appear in the timeline.")
    if not 1 <= len(selected) <= 10000:
        raise ValueError("Timeline requires 1–10,000 selected sequences.")
    ordered = replace(project, selected_sequences=selected).ordered_sequences(sequences)
    spans, start = [], 0
    for sequence in ordered:
        ref = SequenceRef.of(sequence)
        timing = TimingMap(project.settings_for(ref), sequence.frame_count)
        end = start + timing.output_frames
        if end > 10000000:
            raise ValueError("Timeline supports at most ten million output frames.")
        spans.append(TimelineSpan(identities[ref], ref, sequence, timing, start, end))
        start = end
    return Timeline(tuple(spans), project.settings.output_fps)


@dataclass(frozen=True)
class DisplayClip:
    reference: SequenceRef
    sequence: Sequence
    timing: TimingMap
    included: bool
    span: TimelineSpan | None
    start: int
    end: int


def display_layout(project: Project, sequences, timeline: Timeline | None) -> tuple[DisplayClip, ...]:
    """Lay online clips end to end in display order, excluded ones included, on a display axis."""
    available = {SequenceRef.of(sequence): sequence for sequence in sequences}
    order = [ref for ref in project.display_order if ref in available]
    if len(order) > 10000:
        raise ValueError("Timeline supports at most 10,000 clips.")
    spans = {span.reference: span for span in timeline.spans} if timeline is not None else {}
    selected = set(project.selected_sequences)
    clips, start = [], 0
    for ref in order:
        sequence = available[ref]
        timing = TimingMap(project.settings_for(ref), sequence.frame_count)
        end = start + timing.output_frames
        if end > 10000000:
            raise ValueError("Timeline supports at most ten million output frames.")
        included = ref in selected
        clips.append(DisplayClip(ref, sequence, timing, included, spans.get(ref) if included else None, start, end))
        start = end
    return tuple(clips)


def output_to_display(layout, frame: int) -> int:
    for clip in layout:
        if clip.span is not None and clip.span.start_frame <= frame < clip.span.end_frame:
            return clip.start + frame - clip.span.start_frame
    raise ValueError("Output frame is outside the displayed clips.")


def display_to_output(layout, display_frame: int) -> int | None:
    """Output frame for a display frame, or None inside an excluded clip."""
    for clip in layout:
        if clip.start <= display_frame < clip.end:
            return None if clip.span is None else clip.span.start_frame + display_frame - clip.start
    raise ValueError("Display frame is outside the displayed clips.")
