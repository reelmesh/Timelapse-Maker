"""Bounded output-clock navigation over whole sequences and their end holds."""
from bisect import bisect_right
from dataclasses import dataclass, field, replace

from .engine import Sequence, TimingMap
from .project import Project, SequenceRef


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
