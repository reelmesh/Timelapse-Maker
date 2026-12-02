"""Readable export file names shared by the GUI, CLI and MCP adapters."""
import re
import string

DEFAULT_TEMPLATE = "{prefix} – {sequence}"
LEGACY_TEMPLATE = "legacy"
TOKENS = ("prefix", "sequence", "folder", "codec", "fps", "size")
PREFERENCE_KEY = "export-name-template"
MAX_TEMPLATE = 200
# Leaves room for " (NNN)" and the container extension inside a 255-byte file name.
MAX_STEM_BYTES = 200
_SEPARATORS = " \t-–—_.,·"
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
_SAMPLE = dict(prefix="Night sky", sequence="P1290001", folder="Photos", codec="h264", fps="24fps", size="original")


def _parts(template):
    """Split a template into (literal, token) pairs; raises ValueError on bad braces."""
    try:
        parsed = list(string.Formatter().parse(template))
    except ValueError as error:
        raise ValueError("The file name template has unbalanced braces; use {token} pairs.") from error
    for _literal, field, spec, conversion in parsed:
        if field is not None and (field not in TOKENS or spec or conversion):
            _bad(field)
    return [(literal, field) for literal, field, _spec, _conversion in parsed]


def _bad(field):
    raise ValueError(f"Unknown file name token {{{field}}}. Use: " + ", ".join(f"{{{t}}}" for t in TOKENS) + ".")


def validate_template(template: str) -> None:
    if not isinstance(template, str) or not template.strip():
        raise ValueError("The file name template cannot be empty.")
    if template == LEGACY_TEMPLATE:
        return
    if len(template) > MAX_TEMPLATE:
        raise ValueError(f"The file name template is longer than {MAX_TEMPLATE} characters.")
    if any(c in template for c in "/\\\0"):
        raise ValueError("The file name template cannot contain / or \\.")
    if not _render(template, _SAMPLE, fallback=""):
        raise ValueError("The file name template would produce an empty file name.")


def _sanitize(text):
    text = re.sub(r"\s+", " ", _INVALID.sub("_", text))
    return text.strip(_SEPARATORS)


def _render(template, values, fallback):
    parts = []
    for literal, field in _parts(template):
        if literal:
            parts.append((False, literal))
        if field is not None:
            parts.append((True, _sanitize(str(values.get(field) or ""))))
    # Drop each empty token with one adjacent separator-only literal so no dash is left dangling.
    def separator(i):
        return 0 <= i < len(parts) and not parts[i][0] and not parts[i][1].strip(_SEPARATORS)
    i = 0
    while i < len(parts):
        if parts[i][0] and not parts[i][1]:
            del parts[i]
            if separator(i - 1):
                del parts[i - 1]
                i -= 1
            elif separator(i):
                del parts[i]
            continue
        i += 1
    name = _sanitize("".join(text for _token, text in parts))
    name = name.encode("utf-8")[:MAX_STEM_BYTES].decode("utf-8", "ignore").strip(_SEPARATORS)
    if name.split(".")[0].upper() in _RESERVED:
        name += "_"
    return name or fallback


def render_name(template, *, prefix, sequence, folder, codec, fps, size) -> str:
    """Return a filesystem-safe file stem (no extension) for a validated template."""
    validate_template(template)
    if template == LEGACY_TEMPLATE:
        raise ValueError("The legacy template is resolved by engine.output_path, not render_name.")
    return _render(template, dict(prefix=prefix, sequence=sequence, folder=folder, codec=codec, fps=fps, size=size),
                   fallback="timelapse")


def resolve_template(template=None) -> str:
    """Return the explicit template, else the (possibly frozen) application preference."""
    if template is None:
        from .preferences import runtime_values
        template = runtime_values().get(PREFERENCE_KEY) or DEFAULT_TEMPLATE
    validate_template(template)
    return template


def disambiguate(paths):
    """Append " (2)", " (3)"… to repeated paths in order; the first occurrence keeps its name."""
    key = lambda path: str(path).casefold()  # exFAT/NTFS export drives are case-insensitive.
    taken = {key(path) for path in paths}
    seen, result = set(), []
    for path in paths:
        if key(path) in seen:
            n = 2
            while key(candidate := path.with_name(f"{path.stem} ({n}){path.suffix}")) in taken:
                n += 1
            path = candidate
            taken.add(key(path))
        seen.add(key(path))
        result.append(path)
    return tuple(result)
