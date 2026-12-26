"""Application preferences shared by GUI and headless adapters; never project edits."""
from contextvars import ContextVar
from contextlib import contextmanager
from functools import wraps
import hashlib
import json
import threading


SCHEMA_ID = "io.github.reelmesh.TimelapseMaker"
DEFAULTS = {
    "last-input-folder": "",
    "last-output-folder": "",
    "restore-last-folders": True,
    "show-hardware-meters": True,
    "show-canvas-overlay": True,
    "toolbar-labels": False,
    "preview-cache-mib": 5120,
    "proxy-disk-gib": 0,
    "render-cache-gib": 0,
    "proxy-quality": "medium",
    "proxy-on-open": "ask",
    "cache-roots": "",
    "cache-idle-days": 0,
    "autosave-minutes": 3,
    "backup-count": 10,
    "backup-mib": 256,
    "history-count": 20,
    "resource-profile": "balanced",
    "delivery-mode": "exclusive",
    "worker-threads": 0,
    "worker-memory-mib": 0,
    "worker-vram-mib": 0,
    "worker-priority": "normal",
    "processing-backend": "auto",
    "render-on-battery": False,
    "export-name-template": "{prefix} – {sequence}",
    "guide-thirds": False,
    "guide-safe-area": False,
    "open-folder-after-export": False,
    "lens-auto-apply": True,
    "review-policy": "suggest",
    "review-automatic-rules": "",
    "review-exclude-duplicates": False,
    "interface-scale": 1.0,
    "icon-style": "color",
}
FOLDER_KEYS = ("last-input-folder", "last-output-folder")
WINDOW_KEYS = ("window-maximized", "window-width", "window-height")  # window state in the same schema; not a preference, never reset
_LOCK = threading.RLock()
_RUNTIME_VALUES = ContextVar("runtime_preferences", default=None)


def store():
    """Return GSettings when available without importing GTK or requiring a display."""
    try:
        from gi.repository import Gio
        source = Gio.SettingsSchemaSource.get_default()
        if source and source.lookup(SCHEMA_ID, True):
            return Gio.Settings.new(SCHEMA_ID)
    except (ImportError, ValueError, RuntimeError):
        pass
    return None


def _validate(patch):
    if not isinstance(patch, dict):
        raise ValueError("Preferences patch must be an object.")
    for key, value in patch.items():
        if key not in DEFAULTS:
            raise ValueError(f"Unknown preference: {key}")
        # JSON clients may send a whole number such as 1 for a float preference.
        if type(DEFAULTS[key]) is float and type(value) is int:
            value = patch[key] = float(value)
        if type(value) is not type(DEFAULTS[key]):
            raise ValueError(f"Invalid type for preference: {key}")
        if isinstance(value, str):
            try:
                value.encode("utf-8")
            except UnicodeError as error:
                raise ValueError(f"Invalid text for preference: {key}") from error
            if "\0" in value:
                raise ValueError(f"Invalid text for preference: {key}")
        if key == "preview-cache-mib" and not 128 <= value <= 5120:
            raise ValueError("Preview cache must be between 128 and 5120 MiB.")
        if key == "proxy-disk-gib" and not 0 <= value <= 2000:
            raise ValueError("Proxy disk budget must be 0 (Automatic) or between 1 and 2000 GiB.")
        if key == "render-cache-gib" and not 0 <= value <= 2000:
            raise ValueError("Render cache budget must be 0 (Automatic) or between 1 and 2000 GiB.")
        if key == "proxy-quality" and value not in {"low", "medium", "high"}:
            raise ValueError("Proxy quality must be low, medium or high.")
        if key == "review-policy" and value not in {"suggest", "report", "automatic"}:
            raise ValueError("Choose report, suggest or automatic for photo review.")
        if key == "review-automatic-rules" and value:
            from .frame_review import RULES
            rules = value.split(',')
            if len(set(rules)) != len(rules) or any(rule not in RULES for rule in rules):
                raise ValueError("Choose each known automatic photo review rule once.")
        if key == "proxy-on-open" and value not in {"ask", "build", "viewed"}:
            raise ValueError("Missing proxy handling must be ask, build or viewed.")
        if key == "cache-roots" and value:
            from .cache_storage import parse_cache_roots
            parse_cache_roots(value)
        if key == "cache-idle-days" and not 0 <= value <= 3650:
            raise ValueError("Cache expiry must be 0 (off) or between 1 and 3650 days.")
        if key == "autosave-minutes" and not 0 <= value <= 120:
            raise ValueError("Autosave must be 0 (off) or between 1 and 120 minutes.")
        if key in {"backup-count", "history-count"} and not 0 <= value <= 100:
            raise ValueError("Set the number of saved backups or history steps between 0 and 100.")
        if key == "backup-mib" and not 16 <= value <= 4096:
            raise ValueError("Version storage must be between 16 and 4096 MiB.")
        if key == "delivery-mode" and value not in ("exclusive", "background", "adaptive"):
            raise ValueError("Choose Exclusive, Background or Adaptive delivery.")
        if key == "resource-profile":
            from .resources import PROFILE_LABELS
            if value not in PROFILE_LABELS:
                raise ValueError("Unknown resource profile.")
        if key == "worker-threads" and not 0 <= value <= 8:
            raise ValueError("Worker threads must be 0 (Automatic) or between 1 and 8.")
        if key == "worker-memory-mib" and value and not 4096 <= value <= 1048576:
            raise ValueError("Worker memory must be 0 (Automatic) or between 4096 and 1048576 MiB.")
        if key == "worker-vram-mib" and not 0 <= value <= 1048576:
            raise ValueError("Video memory must be 0 (Automatic) or between 1 and 1048576 MiB.")
        if key == "worker-priority" and value not in {"normal", "low"}:
            raise ValueError("Worker priority must be normal or low.")
        if key == "processing-backend" and value not in {"cpu", "auto", "cuda", "hip"}:
            raise ValueError("Processing backend must be cpu, auto, cuda or hip.")
        if key == "interface-scale" and not 0.5 <= value <= 2.0:
            raise ValueError("Interface scale must be between 0.5 and 2.0.")
        if key == "icon-style" and value not in {"color", "mono"}:
            raise ValueError("Icon style must be color or mono.")
        if key == "export-name-template":
            _validate_template(value)


def _validate_template(value):
    try:
        from .naming import validate_template
    except ImportError:
        # shortcut: structural check only until timelapse_maker/naming.py is present.
        if not value or len(value) > 200 or "/" in value:
            raise ValueError("Export file name template must be 1-200 characters without '/'.") from None
        return
    validate_template(value)


def read_preferences(settings=None):
    with _LOCK:
        settings = store() if settings is None else settings
        values = DEFAULTS.copy()
        if settings is not None:
            schema = settings.props.settings_schema
            for key in values:
                if schema.has_key(key):
                    values[key] = settings.get_value(key).unpack()
        encoded = json.dumps(values, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return {"values": values, "revision": hashlib.sha256(encoded).hexdigest()}


def update_preferences(patch, expected_revision=None, settings=None):
    _validate(patch)
    if expected_revision is not None and not isinstance(expected_revision, str):
        raise ValueError("Preference revision must be a string.")
    with _LOCK:
        settings = store() if settings is None else settings
        current = read_preferences(settings)
        if expected_revision is not None and expected_revision != current["revision"]:
            from .operations import ConflictError
            raise ConflictError("Preferences changed; read them again before updating.")
        if not patch:
            return current
        if settings is None:
            raise RuntimeError("Preferences schema is unavailable; install the application schema before saving.")
        for key in patch:
            if not settings.props.settings_schema.has_key(key):
                raise RuntimeError(f"Preference schema is outdated; missing key: {key}")
            if not settings.is_writable(key):
                raise PermissionError(f"Preference is not writable: {key}")
        # shortcut: GSettings has no cross-process CAS; revisions guard snapshots, not competing simultaneous writers.
        settings.delay()
        try:
            for key, value in patch.items():
                setter = {bool: settings.set_boolean, int: settings.set_int, float: settings.set_double,
                          str: settings.set_string}[type(value)]
                if not setter(key, value):
                    raise RuntimeError(f"Could not save preference: {key}")
            settings.apply()
            settings.sync()
        except Exception:
            settings.revert()
            raise
        return read_preferences(settings)


def reset_preferences(settings=None, expected_revision=None):
    """Restore defaults through the guarded update path; remembered folders are user data, not settings."""
    settings = store() if settings is None else settings
    schema = settings.props.settings_schema if settings is not None else None
    # An older installed schema lacks newer keys; reset what it has instead of failing entirely.
    patch = {key: value for key, value in DEFAULTS.items()
             if key not in FOLDER_KEYS and (schema is None or schema.has_key(key))}
    # Interface scale defaults to "fit this monitor": clear the stored value rather than writing 1.0.
    automatic = "interface-scale" in patch and callable(getattr(settings, "reset", None))
    if automatic:
        del patch["interface-scale"]
    result = update_preferences(patch, expected_revision=expected_revision, settings=settings)
    if automatic:
        with _LOCK:
            settings.reset("interface-scale")
        result = read_preferences(settings)
    return result


def runtime_values():
    bound = _RUNTIME_VALUES.get()
    return read_preferences()["values"] if bound is None else bound


@contextmanager
def use_runtime_preferences(values):
    """Run one frozen delivery without updating the user's live settings or recalling paths."""
    values = dict(values)
    _validate(values)
    token = _RUNTIME_VALUES.set({**DEFAULTS, **values})
    try:
        yield
    finally:
        _RUNTIME_VALUES.reset(token)


def freeze_runtime_preferences(function):
    """Keep one synchronous operation's policy stable while live preferences change."""
    @wraps(function)
    def run(*args, **kwargs):
        token = _RUNTIME_VALUES.set(runtime_values())
        try:
            return function(*args, **kwargs)
        finally:
            _RUNTIME_VALUES.reset(token)
    return run
