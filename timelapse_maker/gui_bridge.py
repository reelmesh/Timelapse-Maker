"""Opt-in local GUI transport; GTK dispatch is supplied by the application."""
import base64
import json
import math
import os
from pathlib import Path
import socket
import stat
import struct
import threading
import time

from .access import FileScope


MAX_MESSAGE_BYTES = 4 * 1024**2
MAX_PNG_BYTES = 2 * 1024**2
REQUEST_TIMEOUT = 5.0


def scope_from_environment():
    roots = []
    for name in ("TIMELAPSE_GUI_READ_ROOTS", "TIMELAPSE_GUI_WRITE_ROOTS"):
        try:
            value = json.loads(os.environ[name])
        except (KeyError, ValueError) as error:
            raise ValueError(f"{name} must be an explicit JSON list of absolute directory paths.") from error
        if not isinstance(value, list) or not all(isinstance(root, str) for root in value):
            raise ValueError(f"{name} must be a JSON list of absolute directory paths.")
        roots.append(value)
    return FileScope(*roots)


def _endpoint(path, *, create=False):
    path = Path(path)
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("GUI socket must use an absolute path without parent traversal.")
    path = path.parent.resolve() / path.name
    if create:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or stat.S_IMODE(parent.st_mode) != 0o700:
        raise PermissionError("GUI socket requires an owned private 0700 parent directory.")
    if path.is_symlink():
        raise ValueError("GUI socket cannot be a symlink.")
    if not create:
        endpoint = path.lstat()
        if (not stat.S_ISSOCK(endpoint.st_mode) or endpoint.st_uid != os.getuid()
                or stat.S_IMODE(endpoint.st_mode) != 0o600):
            raise PermissionError("GUI endpoint must be an owned 0600 Unix socket.")
    return path


def _peer(connection):
    _pid, uid, _gid = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != os.getuid():
        raise PermissionError("GUI bridge accepts only the same user.")


def _receive(connection, *, timeout=None):
    timeout = REQUEST_TIMEOUT if timeout is None else timeout
    def invalid_number(value):
        raise ValueError(f"Invalid JSON number: {value}")

    def read(length):
        data = bytearray()
        deadline = time.monotonic() + timeout
        while len(data) < length:
            connection.settimeout(max(0.001, deadline - time.monotonic()))
            if time.monotonic() >= deadline:
                raise TimeoutError("GUI message timed out.")
            chunk = connection.recv(min(65536, length - len(data)))
            if not chunk:
                raise ValueError("Incomplete GUI message.")
            data.extend(chunk)
        return bytes(data)

    length, = struct.unpack("!I", read(4))
    if not 0 < length <= MAX_MESSAGE_BYTES:
        raise ValueError("GUI messages must be no larger than 4 MiB.")
    return json.loads(read(length), parse_constant=invalid_number)


def _send(connection, value):
    data = json.dumps(value, allow_nan=False, separators=(",", ":")).encode("utf-8")
    if len(data) > MAX_MESSAGE_BYTES:
        raise ValueError("GUI response exceeds 4 MiB.")
    connection.settimeout(REQUEST_TIMEOUT)
    connection.sendall(struct.pack("!I", len(data)) + data)


def validate_arguments(action, arguments):
    fields = {
        "inspect": set(),
        "edit": {"session_id", "expected_revision", "patch"},
        "history": {"session_id", "expected_revision", "action"},
        "viewer": {"session_id", "expected_revision", "expected_view_revision", "patch"},
        "capture": {"session_id", "expected_revision", "expected_view_revision", "view"},
        "file": {"session_id", "expected_revision", "action", "path", "overwrite", "discard", "review", "choices"},
        "playback": {"session_id", "expected_revision", "action"},
        "export": {"session_id", "expected_revision", "action", "overwrite"},
        "operation": {"operation_id"},
    }
    if not isinstance(action, str) or action not in fields:
        raise ValueError("Unknown GUI action.")
    if action == "file" and isinstance(arguments, dict) and "allow_upgrade" in arguments:
        fields["file"].add("allow_upgrade")
    if not isinstance(arguments, dict) or set(arguments) != fields[action]:
        raise ValueError(f"GUI {action} requires exactly: {', '.join(sorted(fields[action])) or 'no arguments'}.")
    if "session_id" in arguments and (not isinstance(arguments["session_id"], str) or not arguments["session_id"]):
        raise ValueError("GUI session ID must be a non-empty string.")
    if "expected_revision" in arguments and (type(arguments["expected_revision"]) is not int
                                              or arguments["expected_revision"] < 0):
        raise ValueError("expected_revision must be a non-negative integer.")
    if "expected_view_revision" in arguments and (not isinstance(arguments["expected_view_revision"], str)
                                                  or not arguments["expected_view_revision"]):
        raise ValueError("expected_view_revision must be a non-empty string from gui-inspect.")
    if "patch" in arguments and not isinstance(arguments["patch"], dict):
        raise ValueError("GUI patch must be an object.")
    if action == "operation" and (not isinstance(arguments["operation_id"], str) or not arguments["operation_id"]):
        raise ValueError("GUI operation ID must be a non-empty string.")
    for key in ("overwrite", "discard", "allow_upgrade"):
        if key in arguments and type(arguments[key]) is not bool:
            raise ValueError(f"GUI {key} must be a boolean.")
    if action in {"file", "playback", "export"}:
        choices = {"file": ("new", "open", "import", "add", "save", "relink_review", "relink"),
                   "playback": ("start", "stop"), "export": ("start", "cancel")}
        if arguments["action"] not in choices[action]:
            raise ValueError(f"Invalid GUI {action} action.")
    if action == "file":
        if arguments["path"] is not None and (not isinstance(arguments["path"], str) or not arguments["path"].strip()):
            raise ValueError("GUI file path must be a non-empty string or null.")
        for key in ("review", "choices"):
            if arguments[key] is not None and not isinstance(arguments[key], dict):
                raise ValueError(f"GUI {key} must be an object or null.")
        if arguments["choices"] is not None and any(not isinstance(key, str) or not isinstance(value, str)
                                                    for key, value in arguments["choices"].items()):
            raise ValueError("GUI choices must map clip IDs to path strings.")
    if action == "history" and arguments["action"] not in ("undo", "redo"):
        raise ValueError("History action must be undo or redo.")
    if action == "capture" and arguments["view"] not in ("source", "output"):
        raise ValueError("Capture view must be source or output.")
    if action == "viewer":
        patch = arguments["patch"]
        if set(patch) - {"workspace", "clip_id", "frame", "view", "zoom", "pan"}:
            raise ValueError("Unknown GUI viewer patch field.")
        for key, choices in (("workspace", ("Sequences", "Framing", "Timing", "Export")),
                             ("view", ("source", "output")), ("zoom", ("fit", "actual", "in", "out"))):
            if key in patch and patch[key] not in choices:
                raise ValueError(f"Invalid viewer {key}.")
        if "clip_id" in patch and (not isinstance(patch["clip_id"], str) or not patch["clip_id"]):
            raise ValueError("Viewer clip ID must be a non-empty string.")
        if "frame" in patch and (type(patch["frame"]) is not int or patch["frame"] < 0):
            raise ValueError("Viewer frame must be a non-negative integer.")
        if "pan" in patch and (not isinstance(patch["pan"], list) or len(patch["pan"]) != 2
                or any(type(value) not in (int, float) or not math.isfinite(value) for value in patch["pan"])):
            raise ValueError("Viewer pan must contain two finite numbers.")


def _validate_envelope(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {"action", "arguments", "read_roots", "write_roots"}:
        raise ValueError("Invalid GUI request envelope.")
    validate_arguments(envelope["action"], envelope["arguments"])
    for key in ("read_roots", "write_roots"):
        if not isinstance(envelope[key], list) or not all(isinstance(root, str) for root in envelope[key]):
            raise ValueError("GUI file roots must be lists of absolute paths.")
    return FileScope(envelope["read_roots"], envelope["write_roots"])


def capture_png(result):
    encoded = result.get("png_base64")
    if not isinstance(encoded, str) or len(encoded) > (MAX_PNG_BYTES + 2) // 3 * 4:
        raise ValueError("GUI capture exceeds the bounded PNG limit.")
    data = base64.b64decode(encoded, validate=True)
    if len(data) > MAX_PNG_BYTES or not data.startswith(b"\x89PNG\r\n\x1a\n") or result.get("mime_type") != "image/png":
        raise ValueError("GUI capture did not return a bounded PNG.")
    return data


def gui_request(path, action, arguments, scope):
    envelope = {"action": action, "arguments": arguments,
                "read_roots": list(map(str, scope.read_roots)), "write_roots": list(map(str, scope.write_roots))}
    _validate_envelope(envelope)
    path = _endpoint(path)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(REQUEST_TIMEOUT + 1)
        connection.connect(str(path))
        _peer(connection)
        _send(connection, envelope)
        response = _receive(connection, timeout=REQUEST_TIMEOUT + 1)
    if not isinstance(response, dict) or set(response) not in ({"result"}, {"error"}):
        raise ValueError("Invalid GUI response.")
    if "error" in response:
        error = response["error"]
        if not isinstance(error, dict) or not isinstance(error.get("message"), str):
            raise ValueError("Invalid GUI error response.")
        from .operations import ConflictError
        kind = {"ValueError": ValueError, "PermissionError": PermissionError,
                "ConflictError": ConflictError, "TypeError": TypeError,
                "OSError": OSError, "TimeoutError": TimeoutError,
                "FileExistsError": FileExistsError, "FileNotFoundError": FileNotFoundError}.get(error.get("type"), RuntimeError)
        raise kind(error.get("message", "GUI request failed."))
    result = response["result"]
    if not isinstance(result, dict):
        raise ValueError("GUI result must be an object.")
    if action == "capture":
        capture_png(result)
    return result


class GuiServer:
    def __init__(self, path, handler, schedule, *, scope):
        self.path = _endpoint(path, create=True)
        self.scope = scope
        self.handler, self.schedule = handler, schedule
        self._closed = threading.Event()
        self._socket = None
        self._thread = None
        self._identity = None

    def start(self):
        if self._socket is not None or self._closed.is_set():
            raise RuntimeError("GUI bridge has already been started or closed.")
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            listener.bind(str(self.path))
            info = self.path.lstat()
            self._identity = (info.st_dev, info.st_ino)
            self.path.chmod(0o600)
            listener.listen(4)
            listener.settimeout(0.2)
            self._socket = listener
            self._thread = threading.Thread(target=self._serve, name="gui-bridge", daemon=True)
            self._thread.start()
        except Exception:
            listener.close()
            self.close()
            raise
        return self

    def _dispatch(self, envelope, connection):
        ready = threading.Event()
        lock = threading.Lock()
        state = {"cancelled": False}
        deadline = time.monotonic() + REQUEST_TIMEOUT
        patch = envelope['arguments'].get('patch') if envelope['action'] == 'edit' else None
        prepare = getattr(self.handler, 'prepare_transfer', None)
        transfer = prepare is not None and isinstance(patch, dict) and bool({'framing_transfer', 'tool_transfer'} & patch.keys())
        callback = (lambda: prepare(envelope)) if transfer else (lambda: self.handler(envelope))

        def invoke():
            with lock:
                previous_timeout = connection.gettimeout()
                try:
                    connection.setblocking(False)
                    connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT)
                except BlockingIOError:
                    pass
                except OSError:
                    state["cancelled"] = True
                else:
                    # EOF or a second message invalidates this one-request connection.
                    state["cancelled"] = True
                finally:
                    try:
                        connection.settimeout(previous_timeout)
                    except OSError:
                        state["cancelled"] = True
                if state["cancelled"] or self._closed.is_set() or time.monotonic() >= deadline:
                    state["cancelled"] = True
                    ready.set()
                    return False
                state["running"] = True
            try:
                result = callback()
                if envelope["action"] == "capture":
                    capture_png(result)
                state["response"] = {"result": result}
            except Exception as error:
                state["response"] = {"error": {"type": type(error).__name__, "message": str(error)}}
            finally:
                ready.set()
            return False

        while True:
            ready.clear()
            self.schedule(invoke)
            while not ready.wait(min(0.05, max(0, deadline - time.monotonic()))):
                if self._closed.is_set() or time.monotonic() >= deadline:
                    with lock:
                        state["cancelled"] = True
                        running = state.get("running", False)
                    raise TimeoutError("GUI request timed out or bridge closed; execution started, inspect before retrying."
                                       if running else "GUI request timed out or bridge closed; queued action cancelled.")
            if state["cancelled"]:
                raise TimeoutError("GUI request expired before dispatch.")
            if not transfer or "error" in state["response"]:
                return state["response"]
            # The frozen input and final commit each get the same disconnect and deadline guard.
            # All path checks and source metadata probes run here on the bridge worker.
            callback = state["response"]["result"]()
            transfer = False
            state["running"] = False

    def _serve(self):
        while not self._closed.is_set():
            try:
                connection, _address = self._socket.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            with connection:
                try:
                    _peer(connection)
                    envelope = _receive(connection)
                    requested = _validate_envelope(envelope)
                    for root in requested.read_roots:
                        self.scope.read(root)
                    for root in requested.write_roots:
                        self.scope.write(root)
                    envelope = {**envelope, "read_roots": list(map(str, requested.read_roots)),
                                "write_roots": list(map(str, requested.write_roots))}
                    response = self._dispatch(envelope, connection)
                    _send(connection, response)
                except Exception as error:
                    try:
                        _send(connection, {"error": {"type": type(error).__name__, "message": str(error)}})
                    except (OSError, ValueError):
                        pass

    def close(self):
        self._closed.set()
        if self._socket is not None:
            self._socket.close()
        if self._identity is not None:
            try:
                info = self.path.lstat()
                if (info.st_dev, info.st_ino) == self._identity:
                    self.path.unlink()
            except FileNotFoundError:
                pass
