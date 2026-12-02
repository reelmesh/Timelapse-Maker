"""Bounded output-clock navigation over whole sequences and their end holds."""
from bisect import bisect_right
from dataclasses import dataclass, field, replace

from .engine import Sequence, TimingMap
from .project import Project, SequenceRef


EDIT_KINDS = ('lens', 'crop', 'straighten', 'pan_zoom', 'warp', 'trim', 'retime', 'deflicker')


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
    if s.straighten_enabled and (s.straighten_mode != 'rotation' or s.straighten_angle
                                 or s.straighten_flip_horizontal or s.straighten_flip_vertical):
        kinds.add('straighten')
    if s.pan_zoom_enabled:
        kinds.add('pan_zoom')
    if s.warp_enabled and s.warp_influence and s.warp_points:
        kinds.add('warp')
    if s.trim_start or s.hold_seconds > 0 or (
            s.trim_end is not None and (frame_count is None or s.trim_end < frame_count - 1)):
        kinds.add('trim')
    if s.retime_enabled and (s.retime_preset != 'linear' or s.retime_speed != 1.0 or s.retime_nodes):
        kinds.add('retime')
    if s.deflicker_enabled and s.deflicker_strength > 0:
        kinds.add('deflicker')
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
