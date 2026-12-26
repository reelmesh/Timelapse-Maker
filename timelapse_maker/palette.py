"""Role colours for custom-drawn widgets (cairo), matching DESIGN.md and workspace.css.

Each value is an (r, g, b) tuple in 0–1 for ctx.set_source_rgb(*colour); use rgba(colour, alpha) for alpha.
"""


def _rgb(hex_colour: str) -> tuple[float, float, float]:
    value = hex_colour.lstrip("#")
    return tuple(round(int(value[i:i + 2], 16) / 255, 3) for i in (0, 2, 4))


def rgba(colour: tuple[float, float, float], alpha: float) -> tuple[float, float, float, float]:
    return (*colour, alpha)


def gdk_rgba(colour, alpha=1.0):
    from gi.repository import Gdk
    value = Gdk.RGBA()
    value.red, value.green, value.blue, value.alpha = *colour, alpha
    return value


APP = _rgb("#111314")
PANEL = _rgb("#1a1c1e")
PANEL_2 = _rgb("#212427")
RAISED = _rgb("#2a2e31")
CLIP = _rgb("#2b3236")
LINE = _rgb("#2f3437")
LINE_STRONG = _rgb("#41474b")
STAGE = _rgb("#0b0c0d")
INK = _rgb("#e9ecea")
MUTED = _rgb("#a6aeb1")
DIM = _rgb("#8a9397")
SELECTION = _rgb("#8fb6e3")
SELECTION_BG = _rgb("#253446")
GUIDE = _rgb("#e6dfcf")      # image geometry: crop bounds, level lines, mesh, lens grid
CURVE = _rgb("#84c8d1")      # editable curves; Pan & Zoom Start
AMBER = _rgb("#ebc48a")      # Pan & Zoom End, holds, warnings
PLAYHEAD = _rgb("#ea8f88")
MARKER = _rgb("#6cb6f5")     # timeline markers (Resolve-like blue, brighter than Selection)
SUCCESS = _rgb("#9bc7ac")
ERROR = _rgb("#eeaaa0")
LIME = _rgb("#c5ee91")       # brand and Render only; never in drawings
FRAME_TOOL = _rgb("#b6a5f3")  # frame-tool family badges: lens, crop, straighten, pan_zoom, warp
TIME_TOOL = _rgb("#eba3cf")   # time-tool family badges: trim, retime, deflicker
