"""Application preferences shared by GUI and headless adapters; never project edits."""
from contextvars import ContextVar
from functools import wraps
import hashlib
import json
import threading


SCHEMA_ID = "io.github.reelmesh.PyTimelapseMaker"
DEFAULTS = {
    "last-input-folder": "",
    "last-output-folder": "",
    "restore-last-folders": True,
    "show-hardware-meters": True,
    "show-canvas-overlay": True,
    "toolbar-labels": False,
    "preview-cache-mib": 5120,
    "processing-backend": "cpu",
    "export-name-template": "{prefix} – {sequence}",
    "guide-thirds": False,
    "guide-safe-area": False,
    "open-folder-after-export": False,
    "lens-auto-apply": True,
}
FOLDER_KEYS = ("last-input-folder", "last-output-folder")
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
        if key == "processing-backend" and value not in {"cpu", "auto", "cuda", "hip"}:
            raise ValueError("Processing backend must be cpu, auto, cuda or hip.")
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
                setter = {bool: settings.set_boolean, int: settings.set_int, str: settings.set_string}[type(value)]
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
    return update_preferences(patch, expected_revision=expected_revision, settings=settings)


def runtime_values():
    bound = _RUNTIME_VALUES.get()
    return read_preferences()["values"] if bound is None else bound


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
