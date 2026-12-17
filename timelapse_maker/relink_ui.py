"""Review verified source replacements without changing the project."""
from gi.repository import Adw, Gtk, Pango


class RelinkReview(Adw.AlertDialog):
    def __init__(self, review, on_apply, on_choose):
        super().__init__(heading='Review folder matches')
        self.choices = {}
        self.rows = []
        self.bound = set()
        for clip in review['clips']:
            complete = [candidate for candidate in clip['candidates'] if candidate['status'] == 'complete']
            if clip['status'] == 'complete' and len(complete) == 1:
                self.choices[clip['clip_id']] = complete[0]['directory']
            self.rows.extend((clip, candidate) for candidate in clip['candidates'])
            if not clip['candidates']:
                self.rows.append((clip, None))
        self.set_body(f"{len(self.choices)} of {len(review['clips'])} clips have a unique complete match. "
                      'Choose a replacement for ambiguous matches; other clips stay offline.')
        self.set_prefer_wide_layout(True)
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, width_request=560)
        path = Gtk.Label(label=review['new_path'], xalign=0, selectable=True, wrap=True,
                         wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=60,
                         css_classes=['monospace'])
        content.append(path)
        self.model = Gtk.StringList.new([str(index) for index in range(len(self.rows))])
        factory = Gtk.SignalListItemFactory()
        factory.connect('setup', self._setup)
        factory.connect('bind', self._bind)
        factory.connect('unbind', self._unbind)
        self.list = Gtk.ListView(model=Gtk.NoSelection.new(self.model), factory=factory,
                                 css_classes=['boxed-list'])
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER,
                                   min_content_height=120, max_content_height=300,
                                   propagate_natural_height=True, vexpand=True)
        scroll.set_child(self.list)
        content.append(scroll)
        content.append(Gtk.Label(label='Complete matches have the expected filenames, file sizes and sampled contents. '
                                       'Applying keeps your edits; save the project when you are ready.',
                                 xalign=0, wrap=True, max_width_chars=60, css_classes=['dim-label']))
        self.set_extra_child(content)
        self.add_response('cancel', 'Cancel')
        self.add_response('choose', 'Choose another folder')
        self.add_response('apply', 'Apply verified matches')
        self.set_response_appearance('apply', Adw.ResponseAppearance.SUGGESTED)
        self.set_default_response('cancel')
        self.set_close_response('cancel')
        self.set_response_enabled('apply', bool(self.choices))

        def response(_dialog, name):
            if name == 'apply' and self.choices:
                on_apply(dict(self.choices))
            elif name == 'choose':
                on_choose()
        self.connect('response', response)

    def _setup(self, _factory, item):
        row = Gtk.Box(spacing=12, margin_start=12, margin_end=12, margin_top=10, margin_bottom=10)
        item.check = Gtk.CheckButton(valign=Gtk.Align.CENTER)
        item.check.connect('toggled', lambda check: self._toggled(item, check))
        row.append(item.check)
        labels = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, hexpand=True)
        item.title = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR, max_width_chars=60)
        item.title.add_css_class('heading')
        item.details = Gtk.Label(xalign=0, wrap=True, wrap_mode=Pango.WrapMode.WORD_CHAR,
                                 max_width_chars=60, css_classes=['dim-label'])
        labels.append(item.title); labels.append(item.details); row.append(labels)
        item.row_index = None
        item.binding = False
        item.set_child(row)

    def _bind(self, _factory, item):
        item.row_index = int(item.get_item().get_string())
        clip, candidate = self.rows[item.row_index]
        ref = clip['reference']
        name = f"{ref['prefix']}{ref['first_number']:0{ref['digits']}d}{ref['suffix']}"
        status = candidate['status'] if candidate else clip['status']
        title = {'complete': 'Complete match', 'partial': 'Partial match', 'missing': 'No match',
                 'unverified': 'Unverified', 'ambiguous': 'Choose a candidate'}.get(status, status.title())
        if clip['status'] == 'ambiguous' and status == 'complete':
            title = 'Complete candidate · choose one'
        item.title.set_label(f'{name} · {title}')
        detail = candidate['directory'] if candidate else ref['directory']
        if candidate and candidate.get('expected') is not None:
            detail += f"\n{candidate['matched']} / {candidate['expected']} filenames and sizes match"
            problems = []
            for key, label in (('missing', 'missing'), ('mismatched', 'different size'), ('sample_mismatch', 'different contents'), ('extra', 'adjacent extra frames')):
                value = candidate.get(key, ())
                count = len(value) if isinstance(value, (list, tuple)) else int(bool(value))
                if count:
                    problems.append(f'{count} {label}')
            if problems:
                detail += ' · ' + ', '.join(problems)
        if status == 'unverified':
            detail += '\nNo saved source details. Open the original media and save before verifying replacements.'
        elif candidate is None:
            detail += '\nNo verified replacement found; saved edits are retained.'
        item.details.set_label(detail)
        item.check.update_property([Gtk.AccessibleProperty.LABEL], [f'{name}: {detail}'])
        item.check.set_sensitive(status == 'complete')
        self.bound.add(item)
        self._refresh(item)

    def _unbind(self, _factory, item):
        self.bound.discard(item)
        item.row_index = None

    def _refresh(self, item):
        clip, candidate = self.rows[item.row_index]
        item.binding = True
        item.check.set_active(candidate is not None and self.choices.get(clip['clip_id']) == candidate['directory'])
        item.binding = False

    def _toggled(self, item, check):
        if item.binding or item.row_index is None:
            return
        clip, candidate = self.rows[item.row_index]
        if candidate is None or candidate['status'] != 'complete':
            self._refresh(item)
            return
        identifier = clip['clip_id']
        if check.get_active():
            self.choices[identifier] = candidate['directory']
        elif self.choices.get(identifier) == candidate['directory']:
            self.choices.pop(identifier)
        for visible in self.bound:
            self._refresh(visible)
        self.set_response_enabled('apply', bool(self.choices))


def present_relink_review(parent, review, on_apply, on_choose):
    dialog = RelinkReview(review, on_apply, on_choose)
    dialog.present(parent)
    return dialog
