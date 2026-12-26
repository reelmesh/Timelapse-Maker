"""Named deliveries share clip edits. Only the displayed output uses the project's live controls."""
from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4

from .delivery_options import ADVANCED_FIELDS, ENCODER_FIELDS
from .engine import RenderSettings, render_settings_from_dict
from .presets import EXPORT_FIELDS
from .project import Crop, PanZoom, Project, Transform

FRAMING = {'crops': Crop, 'pan_zooms': PanZoom, 'transforms': Transform}
SHAPE = tuple(field for model in FRAMING.values() for field in model.__dataclass_fields__)
FIELDS = (*EXPORT_FIELDS, 'output_basename', *SHAPE)
ENCODING = ('codec_id', 'crf', 'scale', 'custom_width', 'custom_height', 'scale_policy', *ENCODER_FIELDS)


@dataclass(frozen=True)
class OutputState:
    output_folder: str
    options: tuple
    crops: tuple = ()
    pan_zooms: tuple = ()
    transforms: tuple = ()


@dataclass(frozen=True)
class Variant:
    id: str
    name: str
    parent: str = ''
    kind: str = 'video'
    format: str = 'png'
    mode: str = 'ticks'
    enabled: bool = True
    state: OutputState | None = None

    def __post_init__(self):
        if not isinstance(self.id, str) or self.id != 'master' and str(UUID(self.id)) != self.id:
            raise ValueError('Invalid output ID.')
        if (not isinstance(self.name, str) or not 1 <= len(self.name) <= 64
                or self.name.strip(' .') != self.name or not self.name.isprintable()
                or any(c in self.name for c in '/\\:*?"<>|') or len(self.name.encode()) > 240):
            raise ValueError('Use a unique output name of 1–64 characters without path separators.')
        if (not isinstance(self.parent, str) or type(self.enabled) is not bool
                or self.mode not in ('ticks', 'retained') or self.kind not in ('video', 'photos')):
            raise ValueError('Invalid output type or selection.')
        from .native import ANIMATION_FORMATS, PHOTO_OUTPUTS
        if not isinstance(self.format, str) or self.format not in PHOTO_OUTPUTS:
            raise ValueError('Choose a supported photo format.')
        if self.format in ANIMATION_FORMATS and self.mode != 'ticks':
            raise ValueError('Choose output ticks for a looped animation.')


MASTER = Variant('master', 'Master')


def rows(project):
    return project.variants or (MASTER,)


def _get(outputs, identifier):
    for output in outputs:
        if output.id == identifier:
            return output
    raise ValueError('Choose an existing output.')


def active(project):
    return _get(rows(project), project.active_variant)


def _capture(project):
    keys = {clip.reference: clip.id for clip in project.clips}
    fields = ENCODING if active(project).parent else FIELDS
    overrides = {} if fields is ENCODING else {
        k: tuple((keys[ref], value) for ref, value in getattr(project, k)) for k in FRAMING}
    return OutputState(project.output_folder, tuple((k, getattr(project.settings, k)) for k in fields), **overrides)


def _proxy_scale(parent, options):
    """Match the master's crop, bars or legacy canvas even after the master changes."""
    width, height = parent['custom_width'], parent['custom_height']
    if parent['scale'] == 'custom' and width and height and parent['scale_policy'] not in ('fit', 'limit'):
        w, h = options['custom_width'], options['custom_height']
        if not (options['scale'] == 'custom' and w and h and w * height == h * width):
            w, h = width, height
            while max(w, h) > 1920 and w % 4 == h % 4 == 0:
                w, h = w // 2, h // 2
        return dict(scale='custom', scale_policy=parent['scale_policy'], custom_width=w, custom_height=h)
    if options['scale'] == 'custom':
        return dict(scale_policy='limit' if 'limit' in (parent.get('scale_policy'), options.get('scale_policy')) else 'fit')
    return dict(scale_policy='legacy')


def _resolve(outputs, item):
    if not item.parent:
        return item.state
    parent = _get(outputs, item.parent).state
    base, options = dict(parent.options), dict(item.state.options)
    options.update(_proxy_scale(base, options))
    return replace(parent, output_folder=item.state.output_folder, options=tuple((base | options).items()))


def validate(project):
    outputs = rows(project)
    if (not isinstance(project.variants, tuple) or len(outputs) > 64 or not all(isinstance(v, Variant) for v in outputs)
            or len({v.id for v in outputs}) != len(outputs)
            or len({v.name.casefold() for v in outputs}) != len(outputs)):
        raise ValueError('Use distinct names and IDs for up to 64 outputs.')
    chosen = _get(outputs, project.active_variant)
    ids = {clip.id: clip.reference for clip in project.clips}
    for v in outputs:
        if v.parent:
            parent = _get(outputs, v.parent)
            if parent.parent or parent.kind != 'video' or v.kind != 'video':
                raise ValueError('A proxy needs an independent video output.')
        if v is chosen:
            if v.state is not None:
                raise ValueError('The selected output already has live settings.')
        elif (not isinstance(v.state, OutputState)
              or any(i not in ids for k in FRAMING for i, _ in getattr(v.state, k))):
            raise ValueError('Missing output settings or unknown clip in framing.')
    if chosen.parent:
        parent = _get(outputs, chosen.parent).state
        required = _proxy_scale(dict(parent.options), vars(project.settings))
        if (any(getattr(project.settings, k) != value for k, value in required.items())
                or any(getattr(project.settings, k) != value for k, value in parent.options if k not in ENCODING)
                or any(dict(getattr(project, k)) != {ids[i]: v for i, v in getattr(parent, k)} for k in FRAMING)):
            raise ValueError('Edit framing, rate and naming on the master, or detach this proxy first.')


def select(project: Project, identifier: str) -> Project:
    if identifier == project.active_variant:
        return project
    saved = _capture(project)
    outputs = tuple(replace(v, state=saved) if v.state is None else v for v in rows(project))
    chosen = _get(outputs, identifier)
    state = _resolve(outputs, chosen)
    refs = {clip.id: clip.reference for clip in project.clips}
    return replace(project, active_variant=identifier, output_folder=state.output_folder,
                   variants=tuple(replace(v, state=None) if v is chosen else v for v in outputs),
                   settings=replace(project.settings, **dict(state.options)),
                   **{k: tuple((refs[i], value) for i, value in getattr(state, k)) for k in FRAMING})


def duplicate_clip(project, original, duplicate):
    def copy(state):
        return replace(state, **{
            k: getattr(state, k) + tuple((duplicate, v) for i, v in getattr(state, k) if i == original)
            for k in FRAMING})
    return tuple(replace(v, state=copy(v.state)) if v.state else v for v in project.variants)


def clear_destinations(project):
    return replace(project, output_folder='', variants=tuple(
        replace(v, state=replace(v.state, output_folder='')) if v.state else v for v in project.variants))


def describe(project):
    return [{**{k: getattr(v, k) for k in Variant.__dataclass_fields__ if k != 'state'},
             'output_folder': v.state.output_folder if v.state else project.output_folder} for v in rows(project)]


def payload(project):
    return [asdict(v) for v in project.variants]


def _decode_state(data, proxy):
    if not isinstance(data, dict) or data.keys() != OutputState.__dataclass_fields__.keys():
        raise ValueError('Invalid stored output.')
    folder = data['output_folder']
    if not isinstance(folder, str) or '\0' in folder:
        raise ValueError('Invalid output folder.')
    fields = ENCODING if proxy else FIELDS
    options = dict(data['options'])
    if len(options) != len(data['options']) or set(options) != set(fields):
        raise ValueError('Stored outputs may only override framing and delivery.')
    settings = render_settings_from_dict(options)
    overrides = {}
    for key, model in FRAMING.items():
        values = data[key]
        if not isinstance(values, (tuple, list)) or proxy and values:
            raise ValueError('Invalid output framing.')
        parsed = {}
        for identifier, fields_data in values:
            if not isinstance(identifier, str) or identifier in parsed or not isinstance(fields_data, dict):
                raise ValueError('Invalid clip in output framing.')
            if set(fields_data) != set(model.__dataclass_fields__):
                raise ValueError('Invalid framing attributes.')
            parsed[identifier] = model.of(render_settings_from_dict(fields_data))
        overrides[key] = tuple(parsed.items())
    return OutputState(folder, tuple((k, getattr(settings, k)) for k in fields), **overrides)


def restore(data):
    if not isinstance(data, list) or not 1 <= len(data) <= 64:
        raise ValueError('Expected 1–64 named outputs.')
    result = []
    for item in data:
        if not isinstance(item, dict) or item.keys() != Variant.__dataclass_fields__.keys():
            raise ValueError('Invalid output entry.')
        try:
            v = Variant(**item)
            if v.state is not None:
                v = replace(v, state=_decode_state(v.state, v.parent))
        except (TypeError, AttributeError, KeyError, OverflowError) as error:
            raise ValueError('Invalid output settings.') from error
        result.append(v)
    return tuple(result)


def edit_variant(project, patch):
    """One undoable operation. Adding a copy or proxy activates it for immediate review."""
    if not isinstance(patch, dict):
        raise ValueError('Choose an output action.')
    action = patch.get('action')
    allowed = {'select': (), 'duplicate': ('name',), 'proxy': ('name',), 'remove': (), 'detach': (),
               'reset': (), 'move': ('index',), 'rename': ('name',),
               'configure': ('kind', 'mode', 'format', 'enabled')}
    if (not isinstance(action, str) or action not in allowed
            or patch.keys() - {'action', 'id', *allowed[action]}):
        raise ValueError('Unknown output action or attributes.')
    outputs = list(rows(project))
    target = _get(outputs, patch.get('id', project.active_variant))
    if action == 'select':
        return select(project, target.id)
    if action in ('duplicate', 'proxy'):
        project = select(project, target.id)
        outputs = list(rows(project))
        target = active(project)
        if action == 'proxy' and (target.parent or target.kind != 'video'):
            raise ValueError('Choose an independent video output to create a proxy.')
        name = patch.get('name')
        item = replace(target, id=str(uuid4()), name=name, enabled=True,
                       parent=target.id if action == 'proxy' else '')
        folder = str(Path(project.output_folder) / item.name) if project.output_folder else ''
        saved = replace(target, state=_capture(project))
        outputs[outputs.index(target)] = saved
        outputs.insert(outputs.index(saved) + 1, item)
        settings = project.settings
        if item.parent:
            codec = 'dnxhr_lb_mov' if settings.codec_id.startswith('dnxhr') else 'prores_proxy_mov'
            width = 1280 if settings.scale == '720p' else 1920
            height = 1920
            if settings.scale == 'custom' and settings.custom_width and settings.custom_height:
                width, height = min(width, settings.custom_width), min(height, settings.custom_height)
            options = dict(codec_id=codec, scale='custom', scale_policy='limit',
                           custom_width=width, custom_height=height)
            defaults = RenderSettings()
            options.update({key: getattr(defaults, key) for key in ENCODER_FIELDS})
            options.update(_proxy_scale(vars(settings), options))
            settings = replace(settings, **options)
        return replace(project, variants=tuple(outputs), active_variant=item.id,
                       output_folder=folder, settings=settings)
    if action == 'remove':
        if len(outputs) == 1 or any(v.parent == target.id for v in outputs):
            raise ValueError('Retain one output and detach or remove linked proxies first.')
        if target.id == project.active_variant:
            project = select(project, next(v.id for v in outputs if v is not target))
        return replace(project, variants=tuple(v for v in project.variants if v.id != target.id))
    if action == 'reset':
        project = select(project, target.id)
        defaults = RenderSettings()
        return replace(project, settings=replace(project.settings, **{k: getattr(defaults, k) for k in SHAPE}),
                       crops=(), pan_zooms=(), transforms=())
    if action == 'detach':
        if not target.parent:
            raise ValueError('This output is already independent.')
        project = select(project, target.id)
        outputs = list(rows(project))
        target = active(project)
        outputs[outputs.index(target)] = replace(target, parent='')
    elif action == 'move':
        index = patch.get('index')
        if type(index) is not int or not 0 <= index < len(outputs):
            raise ValueError('Choose a position in the output list.')
        outputs.remove(target)
        outputs.insert(index, target)
    else:
        changes = {k: patch[k] for k in allowed[action] if k in patch}
        if not changes:
            raise ValueError('Choose a new name or output preference.')
        if changes.get('kind') == 'photos' and target.kind != 'photos':
            project = select(project, target.id)
            outputs = list(rows(project))
            target = active(project)
            defaults = RenderSettings()
            project = replace(project, settings=replace(project.settings, **{
                key: getattr(defaults, key) for key in ADVANCED_FIELDS}))
        outputs[outputs.index(target)] = replace(target, **changes)
    return replace(project, variants=tuple(outputs))
