"""Opt-in import of a published handoff into the current, empty Resolve Studio bin on a Linux host."""
from __future__ import annotations

from dataclasses import dataclass
from importlib import util
import json
import os
from pathlib import Path
import re
import sys
import threading

from .persistent_queue import _check_file, _digest, _encode
from .relink import _check
from .rendering import _directory_id, _output_identity
from .resolve_handoff import _file_digest


_INSTALLATION = Path('/opt/resolve')
_FLATPAK = Path('/.flatpak-info')
_MASTER = re.compile(r'Masters/(?:assembly|[0-9]{4,5}-[0-9a-f]{8})\.mov')
_LOCK = threading.Lock()
_API = None


def capability(*, edition='free', local_permission=False):
    """Check only the local environment. A client must request an explicit preview to contact Studio."""
    if edition != 'studio':
        reason = 'Direct import requires Resolve Studio. Import the Masters folder manually in Resolve Free.'
    elif _FLATPAK.exists() or os.environ.get('FLATPAK_ID'):
        reason = 'Direct import is unavailable inside Flatpak. Link the handoff files in Resolve instead.'
    elif sys.platform != 'linux' or sys.maxsize < 2**32:
        reason = 'Direct import is available only in the 64-bit Linux host application.'
    elif local_permission is not True:
        reason = 'Confirm local scripting permission in Resolve Studio before requesting a preview.'
    else:
        reason = ''
        for relative in ('Developer/Scripting/README.txt', 'Developer/Scripting/Modules/DaVinciResolveScript.py',
                         'libs/Fusion/fusionscript.so'):
            path = _INSTALLATION / relative
            try:
                if (path.resolve() != path or not path.is_file() or not os.access(path, os.R_OK)
                        or any(item.stat().st_mode & 0o022 for item in (path, *path.parents) if item == _INSTALLATION
                               or _INSTALLATION in item.parents)):
                    raise ValueError
            except (OSError, ValueError, RuntimeError):
                reason = 'A trusted, readable Resolve scripting installation is required under /opt/resolve.'
                break
    return dict(available=not reason, reason=reason)


def _connect():
    """Use only the fixed local vendor extension. Never load a module or host from a supplied path."""
    global _API
    if _API is None:
        library = _INSTALLATION / 'libs/Fusion/fusionscript.so'
        spec = util.spec_from_file_location('fusionscript', library)
        if spec is None or spec.loader is None:
            raise RuntimeError('The Resolve Studio scripting library cannot be loaded.')
        module = util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _API = module
    return _API.scriptapp('Resolve')


def _text(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 1024 or not value.isprintable():
        raise ValueError('Resolve Studio did not identify its project and bin. Import manually instead.')
    return value


def _target():
    try:
        resolve = _connect()
        if resolve is None:
            raise ValueError('Open Resolve Studio with local scripting permission, then choose an empty bin.')
        if resolve.GetProductName() not in ('DaVinci Resolve Studio', 'Resolve Studio'):
            raise ValueError('The running application did not identify itself as Resolve Studio.')
        version = _text(resolve.GetVersionString())
        project = resolve.GetProjectManager().GetCurrentProject()
        if project is None:
            raise ValueError('Open the desired project in Resolve Studio.')
        pool = project.GetMediaPool()
        folder = pool.GetCurrentFolder()
        if folder is None or folder.GetClipList() != []:
            raise ValueError('Select an empty destination bin in Resolve Studio, then review the import again.')
        return pool, (version, _text(project.GetUniqueId()), _text(project.GetName()),
                      _text(folder.GetUniqueId()), _text(folder.GetName()))
    except ValueError:
        raise
    except Exception as error:
        raise RuntimeError('Could not inspect the current Studio project and bin. Check local scripting permission.') from error


def _folder_id(folder):
    if (folder.resolve() != folder or not folder.is_dir() or (folder / 'Masters').is_symlink()
            or not (folder / 'Masters').is_dir()):
        raise ValueError('Select a local handoff folder with an unlinked Masters directory.')
    return _directory_id(folder), _directory_id(folder / 'Masters')


@dataclass(frozen=True)
class StudioImport:
    folder: Path
    masters: tuple
    target: tuple
    token: str

    def summary(self):
        version, _, project, _, bin_name = self.target
        return dict(version=version, project=project, bin=bin_name, masters=list(self.masters), token=self.token)


def _review(folder, edition, local_permission, cancelled):
    available = capability(edition=edition, local_permission=local_permission)
    if not available['available']:
        raise ValueError(available['reason'])
    _check(cancelled)
    folder = Path(folder).expanduser().absolute()
    anchor = _folder_id(folder)
    path = folder / 'manifest.json'
    stamp = _output_identity(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError('Choose a handoff containing its original manifest.json.')
    raw = _check_file(path, 64 * 1024**2)
    try:
        data = json.loads(raw)
        if (not isinstance(data, dict) or type(data.get('version')) is not int or data['version'] != 1
                or data.get('master_codec') not in ('prores_mov', 'dnxhr_hqx_mov')
                or not isinstance(data.get('assets'), list) or not 1 <= len(data['assets']) <= 10000):
            raise ValueError
        assets = {}
        for row in data['assets']:
            name, digest, length = row['master'], row['master_sha256'], row['master_bytes']
            if (not _MASTER.fullmatch(name) or name in assets or not re.fullmatch('[a-f0-9]{64}', digest)
                    or type(length) is not int or length < 1):
                raise ValueError
            assets[name] = (digest, length)
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise ValueError('Invalid handoff manifest. Choose an intact, verified Resolve handoff.') from error
    identities = {}
    for name, expected in assets.items():
        _check(cancelled)
        source = folder / name
        identities[source] = _output_identity(source)
        if _file_digest(source, cancelled, sync=False) != expected:
            raise ValueError('A master has changed since publication. Review or create a fresh handoff.')
    _check(cancelled)
    def check_files(stop=cancelled):
        if _folder_id(folder) != anchor or stamp != _output_identity(path):
            raise ValueError('The handoff changed during inspection. Review again.')
        for item, signature in identities.items():
            _check(stop)
            if _output_identity(item) != signature:
                raise ValueError('The handoff changed during inspection. Review again.')
    _, target = _target()
    check_files()
    token = _digest(_encode([str(folder), anchor, stamp[1], _digest(raw), target,
                             [identity for _, identity in identities.values()]]))
    return StudioImport(folder, tuple(assets), target, token), check_files


def review_import(folder, *, edition='free', local_permission=False, cancelled=None):
    """Verify every master, read the current Studio destination and return a non-mutating preview."""
    with _LOCK:
        plan, _ = _review(folder, edition, local_permission, cancelled)
        return plan


def import_masters(plan, *, token, confirmed=False, local_permission=False, cancelled=None):
    """One explicit media addition. No automatic retries, relinking, timeline creation or saves."""
    preview = plan if isinstance(plan, StudioImport) else None
    if (confirmed is not True or not isinstance(token, str) or not re.fullmatch('[a-f0-9]{64}', token)
            or preview is not None and token != preview.token):
        raise ValueError('Confirm the exact reviewed Studio import with its current token.')
    with _LOCK:
        current, check_files = _review(preview.folder if preview else plan, 'studio', local_permission, cancelled)
        if token != current.token or preview is not None and current != preview:
            raise ValueError('The handoff, Studio project or selected bin changed. Review the import again.')
        paths = tuple(str(current.folder / master) for master in current.masters)
        _check(cancelled)
        # A large handoff can take time to stat, even after the initial Studio query.
        pool, target = _target()
        if target != current.target:
            raise ValueError('The Studio project or selected bin changed. Review the import again.')
        # A vendor call can block while the user changes or moves the selected handoff.
        check_files()
        _check(cancelled)
        try:
            items = pool.ImportMedia(list(paths))
            # A moved handoff and an older copy have identical filenames. Verify the
            # actual media locations and the contents of the previously empty bin.
            actual = sorted((item.GetName(), item.GetClipProperty('File Path')) for item in items)
            if actual != sorted((Path(path).name, path) for path in paths):
                raise ValueError
            folder = pool.GetCurrentFolder()
            if (folder.GetUniqueId() != current.target[3]
                    or sorted(item.GetClipProperty('File Path') for item in folder.GetClipList()) != sorted(paths)):
                raise ValueError
            check_files(None)  # Once sent, the vendor call cannot be cancelled or retried.
        except Exception as error:
            raise RuntimeError('Resolve may have imported some masters. Inspect the bin before trying again.') from error
        return dict(success=True, count=len(paths), message=f'Imported {len(paths)} master(s) into the reviewed bin.')
