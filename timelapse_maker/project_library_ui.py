"""Organise sequences without changing the project's inclusion or output order."""
from concurrent.futures import CancelledError, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
import threading
import time

from gi.repository import Adw, Gdk, GdkPixbuf, GLib, Gtk, Pango

from .window_lifetime import release_dialog
from .project import TAG_COLOURS
from .project_library import (FILTERS, SORTS, ProjectTemplate, Recent, filter_rows, library_rows, list_templates,
                              load_template, recent_projects, review_template, save_template, update_recent)
from .source_changes_ui import ProjectView, project_busy


# Read and update the recent list in request order. A thumbnail already being
# prepared must finish before a subsequent Forget, even after the dialog closes.
_RECENT_IO = ThreadPoolExecutor(max_workers=1, thread_name_prefix='recent-projects')


def _work(task, done, *, recent=False):
    def run():
        try:
            value = task()
        except CancelledError:
            return
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, GLib.Error) as error:
            GLib.idle_add(done, None, str(error))
        else:
            GLib.idle_add(done, value, None)
    if recent:
        _RECENT_IO.submit(run)
    else:
        threading.Thread(target=run, daemon=True, name='project-library').start()


def _thumbnail(image):
    if image is None:
        return b'', 0, 0
    scale = min(160 / image.get_width(), 100 / image.get_height(), 1)
    width, height = max(1, round(image.get_width() * scale)), max(1, round(image.get_height() * scale))
    small = image.scale_simple(width, height, GdkPixbuf.InterpType.BILINEAR)
    rgb, stride = small.get_pixels(), small.get_rowstride()
    if small.get_has_alpha():
        return b''.join(rgb[y * stride + x * 4:y * stride + x * 4 + 3] for y in range(height)
                        for x in range(width)), width, height
    return b''.join(rgb[y * stride:y * stride + width * 3] for y in range(height)), width, height


def remember_project(window):
    """Reuse a thumbnail or an already displayed frame. Never start a full-resolution decode."""
    binding = getattr(window, '_project_file', None)
    if binding is None:
        return
    path = binding.path
    project, session = window.history.current, window.history
    sequence = window._preview_sequence() if getattr(window, 'sequences', ()) else None
    opened = time.time_ns()
    window._recent_opened = opened
    attempts = 0

    def capture():
        nonlocal attempts
        if (getattr(window, '_closed', False) or window.history is not session
                or getattr(window, '_recent_opened', None) != opened):
            return False
        image = None
        if sequence:
            if getattr(window, '_shown_path', None) in sequence.frames:
                image = window.preview_pixbuf
            if image is None:
                for frame in (sequence.frames[0], sequence.frames[len(sequence.frames)//2]):
                    image = getattr(window, '_thumbnail_cache', {}).get(frame, (None, None))[0]
                    if image is not None:
                        break
        if attempts == 0 or image is not None:
            def save():
                entry = Recent(path, opened, len(project.clips), *_thumbnail(image))
                update_recent(path, entry=entry)
            def done(_result, error):
                if error and not getattr(window, '_closed', False):
                    window._toast(f'Could not update recent projects. {error}')
            _work(save, done, recent=True)
        attempts += 1
        return image is None and sequence is not None and attempts < 12
    if capture():
        GLib.timeout_add(750, capture)


def _text(label, style='dim-label'):
    return Gtk.Label(label=label, xalign=0, wrap=True, max_width_chars=62, wrap_mode=Pango.WrapMode.WORD_CHAR,
                     css_classes=[style])


def _choice(items, title):
    widget = Gtk.DropDown.new_from_strings(list(items))
    widget.update_property([Gtk.AccessibleProperty.LABEL], [title])
    return widget


def present_library(window):
    if project_busy(window):
        window._toast('Finish the current operation or edit before opening the project library.')
        return
    if getattr(window, '_library_dialog', None):
        window._library_dialog.present(window)
        return window._library_dialog
    if hasattr(window, '_finish_crop_entry') and not window._finish_crop_entry():
        return
    if hasattr(window, '_commit_project_from_ui'):
        window._commit_project_from_ui()
    window._library_dialog = dialog = ProjectLibraryDialog(window)
    dialog.present(window)
    dialog.refresh()
    return dialog


class ProjectLibraryDialog(Adw.Dialog):
    def __init__(self, owner):
        super().__init__(title='Project library', content_width=620, content_height=640)
        self.owner, self.context = owner, ProjectView(owner)
        self.session, self.project, self.sequences = self.context.session, self.context.project, self.context.sequences
        self._closed = self._syncing = False
        self._pending, self._labels = None, {}
        self._review = self._selected = None
        self.rows = self.shown = []
        self.connect('closed', self._dismissed)
        self.connect_after('closed', release_dialog)
        self.connect('close-attempt', self._confirm_close)
        self.stack = Gtk.Stack(vhomogeneous=False, hhomogeneous=False)
        self.notice = _text('')
        self.notice.set_visible(False)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin_start=20,
                          margin_end=20, margin_top=10, margin_bottom=18)
        view = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=content, hscrollbar_policy=Gtk.PolicyType.NEVER))
        view.add_top_bar(Adw.HeaderBar())
        self.set_child(view)
        content.append(Gtk.StackSwitcher(stack=self.stack, halign=Gtk.Align.CENTER))
        content.append(self.notice)
        content.append(self.stack)
        self._organizer()
        self._recents()
        self._templates()
        self.stack.set_visible_child_name('sequences' if self.project.clips else 'recent')

    def _page(self, key, title):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.stack.add_titled(page, key, title)
        return page

    def _dismissed(self, *_):
        self._closed = True
        if self._notes_handler is not None:
            self.notes.get_buffer().disconnect(self._notes_handler)
            self._notes_handler = None
        if self._pending:
            self._pending.set()
        if self.owner._library_dialog is self:
            self.owner._library_dialog = None

    def _confirm_close(self, *_):
        dialog = Adw.AlertDialog(heading='Discard changes to notes and labels?',
                                 body='Apply the changes first to include them in project history.')
        dialog.add_response('back', 'Keep editing')
        dialog.add_response('discard', 'Discard changes')
        dialog.set_default_response('back')
        dialog.set_close_response('back')
        dialog.set_response_appearance('discard', Adw.ResponseAppearance.DESTRUCTIVE)
        dialog.connect('response', lambda _, response: self.force_close() if response == 'discard' else None)
        dialog.present(self.owner)

    def _valid(self, *, draft=False):
        if self._closed:
            return False
        if not self.context.current(self.owner):
            self._message('The project changed. Close the library and open it again.')
            return False
        if project_busy(self.owner):
            self._message('Finish the current operation or edit first.')
            return False
        if not draft and self.dirty:
            self._message('Apply your notes and labels on the Sequences page first.')
            return False
        return True

    def _message(self, text):
        self.notice.set_label(text)
        self.notice.set_visible(bool(text))

    def refresh(self):
        def loaded(values, error):
            if self._closed:
                return
            if error:
                self._message(f'Could not read the recent projects list. {error}')
            else:
                self._show_recents(values)
        _work(recent_projects, loaded, recent=True)
        self._load_templates()
        self._load_rows()

    def _load_rows(self):
        project = self.project
        def loaded(rows, error):
            if self._closed or self.project is not project:
                return
            if error:
                self._message(error)
                return
            self.rows = rows
            self._filter()
        _work(lambda: list(library_rows(project, self.sequences)), loaded)

    def _organizer(self):
        page = self._page('sequences', 'Sequences')
        self.search = Gtk.SearchEntry(placeholder_text='Search names, folders, labels and colours')
        self.search.connect('search-changed', self._filter)
        page.append(self.search)
        toolbar = Gtk.Box(spacing=8)
        self.category = _choice(FILTERS.values(), 'Filter sequences')
        self.order = _choice(SORTS.values(), 'Sort this list')
        self.count = _text('')
        self.count.set_hexpand(True)
        for choice in (self.category, self.order):
            choice.connect('notify::selected', self._filter)
            toolbar.append(choice)
        toolbar.append(self.count)
        page.append(toolbar)
        self.selection = Gtk.SingleSelection(autoselect=False, can_unselect=True)
        self.selection.connect('notify::selected', self._select)
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', lambda _, item: item.set_child(Gtk.Label(
            xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, margin_start=12, margin_end=12, margin_top=6, margin_bottom=6)))
        factory.connect('bind', lambda _, item: item.get_child().set_label(item.get_item().get_string()))
        self.listing = Gtk.ListView(model=self.selection, factory=factory, css_classes=['boxed-list'])
        self.listing.update_property([Gtk.AccessibleProperty.LABEL], ['Project sequences'])
        page.append(Gtk.ScrolledWindow(child=self.listing, min_content_height=170, max_content_height=225,
                                       propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER))
        page.append(_text('Sorting and filtering this list keep your export selection and sequence order.'))
        entry = Gtk.Box(spacing=8)
        self.label = Gtk.Entry(max_length=100, placeholder_text='Sequence label', hexpand=True, sensitive=False)
        self.label.update_property([Gtk.AccessibleProperty.LABEL], ['Sequence label'])
        self.colour = _choice([tag.capitalize() or 'No colour' for tag in TAG_COLOURS], 'Colour tag')
        self.colour.set_sensitive(False)
        self.label.connect('changed', self._edit)
        self.colour.connect('notify::selected', self._edit)
        entry.append(self.label)
        entry.append(self.colour)
        page.append(entry)
        page.append(_text('Project notes', 'heading'))
        self.notes = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8, bottom_margin=8,
                                  left_margin=8, right_margin=8)
        self.notes.update_property([Gtk.AccessibleProperty.LABEL], ['Project notes'])
        self.notes.get_buffer().set_text(self.project.notes)
        self._notes_handler = self.notes.get_buffer().connect('changed', self._edited)
        page.append(Gtk.ScrolledWindow(child=self.notes, min_content_height=84, has_frame=True,
                                       hscrollbar_policy=Gtk.PolicyType.NEVER))
        box = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.view = Gtk.Button(label='View sequence', sensitive=False)
        self.view.connect('clicked', self._view)
        self.package = Gtk.Button(label='Collect media…', sensitive=bool(self.project.clips),
                                 tooltip_text='Create a portable package or consolidate originals in a new folder')
        self.package.connect('clicked', self._package)
        self.apply = Gtk.Button(label='Apply notes and labels', sensitive=False, css_classes=['suggested-action'])
        self.apply.connect('clicked', self._apply)
        box.append(self.package)
        box.append(self.view)
        box.append(self.apply)
        page.append(box)

    def _filter(self, *_):
        if self._closed:
            return
        ref = self._selected.ref if self._selected else getattr(self.owner, 'active_ref', None)
        # A filter change must include unsaved labels without committing them.
        rows = (replace(row, label=self._labels[row.ref][0], colour=self._labels[row.ref][1])
                if row.ref in self._labels else row for row in self.rows)
        self.shown = filter_rows(rows, self.search.get_text(), tuple(FILTERS)[self.category.get_selected()],
                                 tuple(SORTS)[self.order.get_selected()])
        self.count.set_label(f'{len(self.shown):,} of {len(self.rows):,}')
        model = Gtk.StringList.new([row.title + '\n' + row.summary for row in self.shown])
        self.selection.set_model(model)
        if self.shown:
            index = next((i for i, row in enumerate(self.shown) if row.ref == ref), 0)
            self.selection.set_selected(index)
        self._select()

    def _select(self, *_):
        index = self.selection.get_selected()
        self._selected = row = self.shown[index] if index < len(self.shown) else None
        self._syncing = True
        try:
            label, colour = self._labels.get(row.ref, self.project.label_for(row.ref)) if row else ('', '')
            self.label.set_text(label)
            self.colour.set_selected(TAG_COLOURS.index(colour))
            self.label.set_sensitive(bool(row))
            self.colour.set_sensitive(bool(row))
            self.view.set_sensitive(bool(row and not row.offline))
        finally:
            self._syncing = False

    @property
    def dirty(self):
        return bool(self._labels) or self.notes.get_buffer().props.text != self.project.notes

    def _edited(self, *_):
        self.set_can_close(not self.dirty)
        self.apply.set_sensitive(self.dirty)

    def _edit(self, *_):
        if not self._syncing and self._selected:
            ref = self._selected.ref
            pair = self.label.get_text().strip(), TAG_COLOURS[self.colour.get_selected()]
            if self.project.label_for(ref) == pair:
                self._labels.pop(ref, None)
            else:
                self._labels[ref] = pair
            self._edited()

    def _apply(self, *_):
        if not self._valid(draft=True):
            return
        labels = {ref: (label, colour) for ref, label, colour in self.project.clip_labels}
        labels.update(self._labels)
        try:
            edited = replace(self.project, notes=self.notes.get_buffer().props.text,
                             clip_labels=tuple((ref, *pair) for ref, pair in labels.items() if any(pair)))
            self.session.commit(edited)
        except ValueError as error:
            self._message(str(error))
            return
        self.owner._apply_project(self.session.current)
        self.context = ProjectView(self.owner)
        self.project = self.context.project
        self._labels.clear()
        self._edited()
        self._invalidate()
        self._load_rows()
        self._message('Notes and labels applied. Save the project to keep your changes.')

    def _view(self, *_):
        if self._valid() and self._selected and not self._selected.offline:
            index = self.owner._sequence_indices[self._selected.ref]
            self.force_close()
            self.owner.sequence_selection.set_selected(index)

    def _package(self, *_):
        if self._valid():
            from .package_ui import present_package
            self.force_close()
            present_package(self.owner)

    def _recents(self):
        page = self._page('recent', 'Recent projects')
        self.recent_search = Gtk.SearchEntry(placeholder_text='Search recent projects and folders')
        self.recent_search.connect('search-changed', self._filter_recent)
        self.recent_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        page.append(self.recent_search)
        page.append(self.recent_list)

    def _show_recents(self, records):
        while self.recent_list.get_first_child():
            self.recent_list.remove(self.recent_list.get_first_child())
        if not records:
            self.recent_list.append(_text('Projects appear here after you open or save them.'))
        for record in records:
            row = Gtk.Box(spacing=12, margin_top=4, margin_bottom=4)
            row.recent = record.path
            image = Gtk.Picture(width_request=96, height_request=58, can_shrink=True)
            if record.pixels:
                texture = Gdk.MemoryTexture.new(record.width, record.height, Gdk.MemoryFormat.R8G8B8,
                                                GLib.Bytes.new(record.pixels), record.width * 3)
                image.set_paintable(texture)
            row.append(image)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True, valign=Gtk.Align.CENTER)
            title = Gtk.Label(label=record.path.stem, xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=['heading'])
            title.set_tooltip_text(str(record.path))
            box.append(title)
            box.append(Gtk.Label(label=f'{record.count:,} sequences · {record.path.parent}', xalign=0,
                                 ellipsize=Pango.EllipsizeMode.MIDDLE, css_classes=['dim-label']))
            row.append(box)
            for title, callback in (('Open', self._open_recent), ('Forget', self._forget)):
                button = Gtk.Button(label=title, valign=Gtk.Align.CENTER)
                button.connect('clicked', callback, record.path)
                row.append(button)
            self.recent_list.append(row)
        self._filter_recent()

    def _filter_recent(self, *_):
        search = self.recent_search.get_text().strip().casefold()
        row = self.recent_list.get_first_child()
        while row:
            row.set_visible(search in str(getattr(row, 'recent', '')).casefold())
            row = row.get_next_sibling()

    def _open_recent(self, _button, path):
        if self._valid():
            self.force_close()
            self.owner._open_recent_project(path)

    def _forget(self, _button, path):
        if getattr(self.owner, '_project_file', None) and self.owner._project_file.path == path:
            self.owner._recent_opened = None
        def done(records, error):
            if not self._closed:
                if error:
                    self._message(error)
                else:
                    self._show_recents(records)
        def forget():
            update_recent(path)
            return recent_projects()
        _work(forget, done, recent=True)

    def _templates(self):
        page = self._page('templates', 'Templates')
        page.append(_text('Capture a project template', 'heading'))
        page.append(_text('Save frame rates, delivery settings and modified tools from the viewed sequence. '
                          'Templates omit photo paths, output names, folders, notes and overwrite permissions.'))
        line = Gtk.Box(spacing=8)
        self.name = Gtk.Entry(placeholder_text='Template name', max_length=64, hexpand=True)
        self.name.update_property([Gtk.AccessibleProperty.LABEL], ['Template name'])
        self.save = Gtk.Button(label='Save template', sensitive=False)
        self.name.connect('changed', lambda entry: self.save.set_sensitive(bool(entry.get_text().strip())))
        self.save.connect('clicked', self._save_template)
        line.append(self.name)
        line.append(self.save)
        page.append(line)
        page.append(_text('Start from a template', 'heading'))
        self.templates = _choice([], 'Saved templates')
        self.templates.connect('notify::selected', self._invalidate)
        self.delivery_only = Gtk.CheckButton(label='Use frame rates and delivery settings only')
        self.delivery_only.connect('toggled', self._invalidate)
        self.review = Gtk.Button(label='Review on this project')
        self.review.connect('clicked', self._review_template)
        self.review_info = _text('')
        self.use = Gtk.Button(label='Apply and Save As…', css_classes=['suggested-action'], sensitive=False,
                              halign=Gtk.Align.END)
        self.use.connect('clicked', self._use_template)
        for item in (self.templates, self.delivery_only, self.review, self.review_info, self.use):
            page.append(item)

    def _invalidate(self, *_):
        if self._pending:
            self._pending.set()
            self._pending = None
        self._review = None
        self.use.set_sensitive(False)
        self.review_info.set_label('')
        self.review.set_sensitive(self.templates.get_selected_item() is not None)

    def _load_templates(self):
        def show(names, error):
            if self._closed:
                return
            self.templates.set_model(Gtk.StringList.new(names or []))
            self._invalidate()
            if error:
                self._message(error)
        _work(list_templates, show)

    def _save_template(self, *_):
        if not self._valid():
            return
        project, name = self.project, self.name.get_text().strip()
        ref = getattr(self.owner, 'active_ref', None) or project.active_sequence or next(iter(project.selected_sequences), None)
        self.name.set_sensitive(False)
        self.save.set_sensitive(False)
        def save():
            template = ProjectTemplate.capture(project, self.sequences, ref)
            return save_template(name, template)
        def done(path, error):
            if self._closed:
                return
            self.name.set_sensitive(True)
            if error:
                self.save.set_sensitive(True)
                self._message(f'Could not save this template. {error}')
            else:
                self._message(f'Saved template {path.stem}.')
                self.name.set_text('')
                self._load_templates()
        _work(save, done)

    def _review_template(self, *_, approve=False):
        item = self.templates.get_selected_item()
        if not self._valid() or not item or self._pending:
            return
        expected = self._review if approve else None
        if approve and not expected:
            return
        self._invalidate()
        project, name = self.project, item.get_string()
        delivery = self.delivery_only.get_active()
        pending = self._pending = threading.Event()
        self.review_info.set_label('Checking the template and included sequences…')
        self.review.set_sensitive(False)
        def run():
            return review_template(project, self.sequences, load_template(name), delivery_only=delivery,
                                   cancelled=pending.is_set)
        def done(result, error):
            if self._closed or self._pending is not pending:
                return
            self._pending = None
            self.review.set_sensitive(True)
            self.review_info.set_label('')
            if not self._valid():
                return
            if error:
                self.review_info.set_label(error)
                return
            report, candidate = result
            if expected:
                if expected != report['token'] or candidate is None:
                    self.review_info.set_label('The template or source photos changed. Review it again.')
                    return
                # The Save As chooser may stay open while a camera is writing.
                # The scan worker checks the same approval before publishing.
                def check_template(sequences, cancelled):
                    try:
                        latest, checked = review_template(project, sequences, load_template(name),
                                                          delivery_only=delivery, cancelled=cancelled)
                    except OSError as error:
                        raise ValueError('The template or its photos are unavailable. Review it again.') from error
                    if checked is None or latest['token'] != expected:
                        raise ValueError('The template or source photos changed. Review it again.')
                    return checked
                self.force_close()
                self.owner._restore_project_version(candidate, save_as=True, template=check_template)
                return
            settings = report['settings']
            scale = settings['scale']
            if scale == 'custom' and settings['custom_width'] and settings['custom_height']:
                scale = f"{settings['custom_width']} × {settings['custom_height']}"
            rate = settings['rate'] or f"{settings['output_fps']:g}"
            details = [f"{settings['codec_id']} · {scale} · {settings['input_fps']:g} fps default input → {rate} fps output"]
            if settings['timecode']:
                details.append('Start timecode · ' + settings['timecode'])
            if report['tools']:
                details.append('Tools for included sequences · ' + ', '.join(tool.replace('_', ' ') for tool in report['tools']))
                if report['compatible']:
                    details.append(f"Replace tool settings on {len(report['changes']):,} of "
                                   f"{len(project.selected_sequences):,} included edits.")
            titles = {row.clip_id: f'{Path(row.ref.directory).name} / {row.title}' for row in self.rows}
            for issue in report['issues'][:5]:
                title = titles.get(issue['clip_id'], issue['clip_id'][:8])
                details.append(f"{title} · {issue['error'] or issue['warning']}")
            if len(report['issues']) > 5:
                details.append(f"{len(report['issues']) - 5:,} more items need review.")
            if not report['compatible']:
                details.append('Review these corrections or use only the frame rates and delivery settings.')
            self.review_info.set_label('\n'.join(details))
            self._review = report['token'] if candidate is not None else None
            self.use.set_sensitive(report['compatible'])
        _work(run, done)

    def _use_template(self, *_):
        self._review_template(approve=True)
