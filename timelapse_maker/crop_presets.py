"""Independent crop snapshots and shared application operations for every adapter."""
from dataclasses import asdict
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat

from ._storage import atomic_write_text
from .engine import RenderSettings, render_settings_from_dict
from .metadata import inspect_frame
from .project import Crop, SequenceRef


CROP_BUILTINS = {
    'Square · 1:1': (1, 1),
    'Vertical · 9:16': (9, 16),
    'Portrait · 4:5': (4, 5),
    'Widescreen · 16:9': (16, 9),
}
MAX_PRESET_BYTES = 8192
MAX_PRESETS = 256


def crop_preset_dir():
    """Read-only lookup; merely opening the preset menu never creates configuration."""
    return Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'timelapse-maker' / 'crop-presets'


def _name(name):
    if (not isinstance(name, str) or name != name.strip() or not 1 <= len(name) <= 64
            or name in {'.', '..'} or any(not (char.isalnum() or char in ' ._-') for char in name)):
        raise ValueError('Use 1–64 letters, numbers, spaces, dots, underscores or hyphens for the crop preset name.')
    if name.casefold() in {builtin.casefold() for builtin in CROP_BUILTINS}:
        raise ValueError('Built-in crop presets cannot be replaced or removed.')
    return name


def _guard(path, check_path):
    if check_path:
        check_path(path)
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise ValueError('Linked crop preset files or directories are not supported.')


def _directory(directory, check_path, *, create=False):
    folder = Path(directory if directory is not None else crop_preset_dir()).expanduser().absolute()
    _guard(folder, check_path)
    if create:
        folder.mkdir(parents=True, exist_ok=True)
        _guard(folder, check_path)
    if folder.exists() and not folder.is_dir():
        raise ValueError('Crop preset directory is not a folder.')
    return folder


def _files(folder):
    if not folder.exists():
        return []
    entries = []
    for path in folder.iterdir():
        if path.suffix == '.json':
            entries.append(path)
            if len(entries) > MAX_PRESETS:
                raise ValueError('Crop preset library exceeds the 256-preset limit.')
    return sorted(entries, key=lambda path: (path.stem.casefold(), path.stem))


@contextmanager
def _mutation_lock(folder, check_path):
    # shortcut: directory flock coordinates local Linux writers; qualify other filesystems/platforms before release there.
    _guard(folder, check_path)
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BlockingIOError('Crop preset library is busy; retry this change.') from None
        _guard(folder, check_path)
        current, opened = folder.stat(), os.fstat(descriptor)
        if (current.st_dev, current.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError('Crop preset library changed while opening it.')
        yield
    finally:
        os.close(descriptor)


def _path(name, directory, check_path, *, create=False):
    name = _name(name)
    folder = _directory(directory, check_path, create=create)
    target = folder / (name + '.json')
    _guard(target, check_path)
    files = _files(folder)
    if any(path.stem.casefold() == name.casefold() and path != target for path in files):
        raise ValueError('A crop preset with that name already exists using different capitalization.')
    return target


def _validated(crop):
    if not isinstance(crop, Crop):
        raise ValueError('Crop preset must contain a crop snapshot.')
    settings = render_settings_from_dict(asdict(crop.apply(RenderSettings())))
    crop = Crop.of(settings)
    if not crop.crop_enabled or crop.crop_width is None or crop.crop_height is None:
        raise ValueError('Enable a crop with explicit width and height before saving a preset.')
    if crop.crop_x + crop.crop_width > 32768 or crop.crop_y + crop.crop_height > 32768:
        raise ValueError('Crop preset exceeds supported source dimensions.')
    return crop


def _contents(name, crop):
    return json.dumps({'version': 1, 'name': _name(name), 'crop': asdict(_validated(crop))}, indent=2) + '\n'


def _decode(name, contents):
    if not isinstance(contents, str) or len(contents.encode('utf-8')) > MAX_PRESET_BYTES:
        raise ValueError('Crop preset must be UTF-8 JSON no larger than 8 KiB.')
    data = json.loads(contents)
    if (not isinstance(data, dict) or set(data) != {'version', 'name', 'crop'}
            or type(data['version']) is not int or data['version'] != 1 or data['name'] != _name(name)
            or not isinstance(data['crop'], dict) or set(data['crop']) != set(Crop.__dataclass_fields__)):
        raise ValueError('Invalid crop preset version, name or snapshot fields.')
    return _validated(Crop(**data['crop']))


def _read(path, check_path):
    _guard(path, check_path)
    # Nonblocking prevents a swapped-in FIFO from hanging the GUI or automation server.
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('Crop presets must be regular JSON files.')
        contents = os.read(descriptor, MAX_PRESET_BYTES + 1)
    finally:
        os.close(descriptor)
    if len(contents) > MAX_PRESET_BYTES:
        raise ValueError('Crop preset exceeds the 8 KiB limit.')
    _guard(path, check_path)
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('Crop preset changed while reading it.')
    return contents.decode('utf-8')


def list_crop_presets(directory=None, *, check_path=None):
    folder = _directory(directory, check_path)
    result = []
    names = set()
    for path in _files(folder):
        name = _name(path.stem)
        if name.casefold() in names:
            raise ValueError('Crop preset names differ only by capitalization.')
        names.add(name.casefold())
        crop = _decode(name, _read(path, check_path))
        result.append({'name': name, 'crop': asdict(crop), 'path': str(path)})
    return result


def load_crop_preset(name, directory=None, *, check_path=None):
    path = _path(name, directory, check_path)
    return _decode(name, _read(path, check_path))


def save_crop_preset(name, crop, directory=None, *, overwrite=False, check_path=None):
    if type(overwrite) is not bool:
        raise ValueError('Preset overwrite must be true or false.')
    contents = _contents(name, crop)
    path = _path(name, directory, check_path)
    folder = _directory(path.parent, check_path, create=True)
    with _mutation_lock(folder, check_path):
        path = _path(name, folder, check_path)
        if not path.exists() and len(_files(folder)) >= MAX_PRESETS:
            raise ValueError('Crop preset library already contains 256 presets.')
        atomic_write_text(path, contents, overwrite=overwrite)
    return path


def remove_crop_preset(name, directory=None, *, check_path=None):
    path = _path(name, directory, check_path)
    with _mutation_lock(path.parent, check_path):
        path = _path(name, path.parent, check_path)
        contents = _read(path, check_path)
        crop = _decode(name, contents)
        _guard(path, check_path)
        path.unlink()
    return _contents(name, crop)


def restore_crop_preset(name, contents, directory=None, *, check_path=None):
    crop = _decode(name, contents)
    return save_crop_preset(name, crop, directory, overwrite=False, check_path=check_path)


def _clip(session, identifier):
    if isinstance(identifier, SequenceRef):
        session._require_ref(identifier)
        return identifier
    return session.resolve_clip(identifier)


def _bounds(session, ref, bounds, check_source):
    if bounds is None:
        metadata = inspect_frame(session.current, session.sequences, session.clip_id(ref), check_path=check_source)
        bounds = (metadata['width'], metadata['height'])
    if (not isinstance(bounds, (tuple, list)) or len(bounds) != 2
            or any(type(value) is not int or not 2 <= value <= 32768 for value in bounds)):
        raise ValueError('Crop presets require source dimensions between 2 and 32768 pixels.')
    return bounds


def _in_bounds(crop, bounds):
    crop = _validated(crop)
    if crop.crop_x + crop.crop_width > bounds[0] or crop.crop_y + crop.crop_height > bounds[1]:
        raise ValueError('Saved crop does not fit this source image; its stored bounds were not changed.')
    return crop


def apply_crop_preset(session, clip_id, name, directory=None, *, expected_revision=None,
                      check_path=None, bounds=None):
    session._check_revision(expected_revision)
    revision = session.revision
    ref = _clip(session, clip_id)
    bounds = _bounds(session, ref, bounds, check_path)
    if name in CROP_BUILTINS:
        width, height = CROP_BUILTINS[name]
        unit = min(bounds[0] // width, bounds[1] // height)
        unit -= unit % 2
        if unit < 2:
            raise ValueError('This source is too small for that ratio with even output dimensions.')
        cw, ch = width * unit, height * unit
        crop = Crop(True, (bounds[0] - cw) // 2, (bounds[1] - ch) // 2, cw, ch,
                    crop_ratio=(width, height))
    else:
        crop = _in_bounds(load_crop_preset(name, directory, check_path=check_path), bounds)
    session.set_crop(ref, crop, expected_revision=revision)
    return crop


def save_clip_crop_preset(session, clip_id, name, directory=None, *, expected_revision=None,
                          overwrite=False, check_path=None, check_source=None, bounds=None):
    session._check_revision(expected_revision)
    revision = session.revision
    ref = _clip(session, clip_id)
    crop = _validated(Crop.of(session.current.settings_for(ref)))
    crop = _in_bounds(crop, _bounds(session, ref, bounds, check_source))
    session._check_revision(revision)
    return save_crop_preset(name, crop, directory, overwrite=overwrite, check_path=check_path)
