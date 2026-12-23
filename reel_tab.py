import json
from tkinter import filedialog, messagebox, ttk
import tkinter as tk

import copy_media as media
from reels import validate_caption, validate_pages, validate_video


class ReelTab:
    pages_action = 'reels_pages'
    publish_action = 'reels_publish'
    stop_type = 'stop_reels'
    results_key = 'reel_results'

    def __init__(self, app, parent):
        self.app = app
        self.root = app.root
        self.frame = ttk.Frame(parent, padding=8)
        self.serial = None
        self.pages = {}
        self.selected = set()
        self.visible = {}
        self.rendering = False
        self.stop_requested = False
        self.video = tk.StringVar(self.root)
        self.caption = tk.StringVar(self.root)
        self.search = tk.StringVar(self.root)
        self.group = tk.StringVar(self.root, value='All groups')
        self.summary = tk.StringVar(self.root, value='Load Pages from selected device.')
        self.frame.columnconfigure(1, weight=1)
        self.frame.rowconfigure(2, weight=1)
        self.load_button = ttk.Button(self.frame, text='Load Pages', command=self.load_pages)
        self.load_button.grid(row=0, column=0, sticky='w', padx=(0, 8))
        self.group_box = ttk.Combobox(self.frame, textvariable=self.group, values=['All groups'],
                                      state='readonly', width=24)
        self.group_box.grid(row=0, column=1, sticky='ew')
        filters = ttk.Frame(self.frame)
        filters.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(6, 6))
        filters.columnconfigure(1, weight=1)
        ttk.Label(filters, text='Search:').grid(row=0, column=0, padx=(0, 6))
        self.search_entry = ttk.Entry(filters, textvariable=self.search)
        self.search_entry.grid(row=0, column=1, sticky='ew')
        self.all_button = ttk.Button(filters, text='Select All Visible', command=self.select_visible)
        self.all_button.grid(row=0, column=2, padx=(6, 6))
        self.clear_button = ttk.Button(filters, text='Clear Selection', command=self.clear_selection)
        self.clear_button.grid(row=0, column=3)
        listing = ttk.Frame(self.frame)
        listing.grid(row=2, column=0, columnspan=2, sticky='nsew')
        listing.columnconfigure(0, weight=1)
        listing.rowconfigure(0, weight=1)
        self.tree = ttk.Treeview(listing, columns=('name', 'group', 'status'), show='headings',
                                 selectmode='extended', height=6)
        for column, label, width in (('name', 'Page', 190), ('group', 'Business / Account', 170),
                                      ('status', 'Status', 120)):
            self.tree.heading(column, text=label)
            self.tree.column(column, width=width, minwidth=75)
        self.tree.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(listing, orient='vertical', command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.tag_configure('ambiguous', foreground='#955000')
        ttk.Label(self.frame, textvariable=self.summary).grid(row=3, column=0, columnspan=2, sticky='w', pady=(4, 0))
        ttk.Label(self.frame, text='Ctrl/Shift selects multiple Pages. Filtered-out selections remain selected.').grid(
            row=4, column=0, columnspan=2, sticky='w', pady=(2, 6))
        self.build_editor()
        actions = ttk.Frame(self.frame)
        actions.grid(row=8, column=0, columnspan=2, sticky='w')
        self.publish_button = ttk.Button(actions, text='Publish Reels', command=self.publish)
        self.publish_button.pack(side='left', padx=(0, 8))
        self.stop_button = ttk.Button(actions, text='Stop After Current Page', command=self.stop)
        self.stop_button.pack(side='left')
        self.tree.bind('<<TreeviewSelect>>', self.on_selection)
        self.tree.bind('<Double-1>', self.show_detail)
        self.group.trace_add('write', lambda *arguments: self.render())
        self.search.trace_add('write', lambda *arguments: self.render())
        self.video.trace_add('write', lambda *arguments: self.update_controls())
        self.caption.trace_add('write', lambda *arguments: self.update_controls())

    def build_editor(self):
        self.video_button = ttk.Button(self.frame, text='Choose Video', command=self.choose_video)
        self.video_button.grid(row=5, column=0, sticky='w', padx=(0, 8))
        ttk.Entry(self.frame, textvariable=self.video, state='readonly').grid(row=5, column=1, sticky='ew')
        ttk.Label(self.frame, text='Reel title / caption:').grid(row=6, column=0, sticky='w', pady=(6, 0))
        self.caption_entry = ttk.Entry(self.frame, textvariable=self.caption)
        self.caption_entry.grid(row=6, column=1, sticky='ew', pady=(6, 0))
        ttk.Label(self.frame, text='Same video and caption for every selected Page. Printable ASCII only.\n'
                                   'Keep phone unlocked, Business Suite in English, and do not touch phone during batch.',
                  wraplength=590).grid(row=7, column=0, columnspan=2, sticky='w', pady=(6, 6))

    def editor_controls(self, enabled):
        return ((self.video_button, enabled), (self.caption_entry, enabled))

    def editor_ready(self):
        return bool(self.video.get()) and bool(self.caption.get().strip())

    @property
    def running(self):
        return self.app.busy and self.app.worker_action == self.publish_action

    def available(self):
        return not self.app.busy and not (self.app.macro_tab and self.app.macro_tab.locked)

    def update_controls(self):
        device = self.app.selected_device()
        serial = device['serial'] if device and device['state'] == 'device' else None
        if self.serial is not None and serial != self.serial:
            self.serial = None
            self.pages.clear()
            self.selected.clear()
            self.group_box.configure(values=['All groups'])
            self.group.set('All groups')
            self.render()
        enabled = self.available()
        for control, active in ((self.load_button, enabled and bool(serial)),
                                *self.editor_controls(enabled),
                                (self.search_entry, enabled),
                                (self.all_button, enabled and bool(self.visible)),
                                (self.clear_button, enabled and bool(self.selected)),
                                (self.publish_button, enabled and bool(serial) and serial == self.serial
                                 and bool(self.selected) and self.editor_ready()),
                                (self.stop_button, self.running and not self.stop_requested)):
            control.configure(state='normal' if active else 'disabled')
        self.group_box.configure(state='readonly' if enabled and self.pages else 'disabled')
        self.tree.configure(selectmode='extended' if enabled else 'none')

    def render(self):
        self.rendering = True
        try:
            self.tree.delete(*self.tree.get_children())
            self.visible = {}
            query = self.search.get().casefold()
            for key, page in self.pages.items():
                if self.group.get() != 'All groups' and page['group'] != self.group.get():
                    continue
                if query not in (page['group'] + ' ' + page['name']).casefold():
                    continue
                row = str(len(self.visible))
                self.visible[row] = key
                self.tree.insert('', 'end', iid=row,
                                 values=(page['name'], page['group'], page['status']),
                                 tags=('ambiguous',) if page.get('ambiguous') else ())
            self.tree.selection_set([row for row, key in self.visible.items() if key in self.selected])
            self.summary.set(f'{len(self.pages)} Pages loaded; {len(self.visible)} visible; '
                             f'{len(self.selected)} selected. Double-click row for result details.'
                             if self.pages else 'Load Pages from selected device.')
        finally:
            self.rendering = False
        self.update_controls()

    def on_selection(self, event=None):
        if self.rendering:
            return
        if not self.available():
            return
        self.selected.difference_update(self.visible.values())
        for row in self.tree.selection():
            key = self.visible.get(row)
            if key and not self.pages[key].get('ambiguous'):
                self.selected.add(key)
            else:
                self.tree.selection_remove(row)
        self.summary.set(f'{len(self.pages)} Pages loaded; {len(self.visible)} visible; {len(self.selected)} selected.')
        self.update_controls()

    def select_visible(self):
        if self.available():
            self.selected.update(key for key in self.visible.values() if not self.pages[key].get('ambiguous'))
            self.render()

    def clear_selection(self):
        if self.available():
            self.selected.clear()
            self.render()

    def show_detail(self, event=None):
        row = self.tree.identify_row(event.y) if event is not None else self.tree.focus()
        key = self.visible.get(row)
        if key:
            page = self.pages[key]
            messagebox.showinfo('Page Result', f'{page["group"]} / {page["name"]}\n'
                                f'{page["status"]}\n{page.get("detail", "")}', parent=self.root)

    def load_pages(self):
        if not self.available():
            return
        request = self.app.device_request(self.pages_action)
        if request:
            self.pages.clear()
            self.selected.clear()
            self.serial = None
            self.render()
            self.app.start_worker(request, 'Loading Business Suite Pages. Keep phone unlocked...')

    def choose_video(self):
        if not self.available():
            return
        path = filedialog.askopenfilename(parent=self.root, title='Choose Reel Video',
                                         filetypes=[('Videos', ' '.join('*' + extension for extension in
                                                                       sorted(media.VIDEO_EXTENSIONS)))])
        if path:
            self.video.set(path)

    def publish(self):
        if not self.available():
            return
        request = self.app.device_request('reels_publish')
        if not request or request['serial'] != self.serial:
            return
        try:
            video = validate_video(self.video.get())
            caption = validate_caption(self.caption.get())
            pages = validate_pages([page for key, page in self.pages.items() if key in self.selected])
        except (OSError, RuntimeError) as error:
            messagebox.showerror('Cannot Publish Reels', str(error), parent=self.root)
            return
        previous = any(self.pages[page['key']]['status'] in ('Published', 'Unknown') for page in pages)
        warning = ('\nWARNING: Selection includes Published/Unknown results. Inspect those Pages first; '
                   'publishing again can create duplicate posts.\n' if previous else '')
        confirmation = (f'Publish immediately to Facebook on {len(pages)} Pages?\n\n'
                        f'Device: {request["serial"]}\nVideo: {video}\nCaption: {caption}\n\n'
                        + '\n'.join(f'{page["group"]} / {page["name"]}' for page in pages)
                        + warning + '\n\nSame video and caption for each Page. No Instagram sharing.\n'
                        'PC original and imported phone video are kept. Keep phone untouched during batch.')
        if not messagebox.askyesno('Confirm Facebook Reel Batch', confirmation, default='no', parent=self.root):
            return
        for page in pages:
            self.pages[page['key']].update(status='Pending', detail='')
        self.stop_requested = False
        self.render()
        request.update(video=str(video), caption=caption, pages=pages)
        self.app.start_worker(request, f'Preparing Reel batch for {len(pages)} Pages...')

    def stop(self):
        if not self.running or self.stop_requested or not self.app.process:
            return
        try:
            self.app.process.stdin.write(json.dumps({'type': self.stop_type}) + '\n')
            self.app.process.stdin.flush()
        except (OSError, ValueError):
            self.app.append_log('Stop request could not be sent. Keep phone untouched until worker finishes.')
            return
        self.stop_requested = True
        self.app.append_log('Stop requested. No further Pages will start; current submission is verified safely.')
        self.update_controls()

    def handle_status(self, event):
        key = event.get('key')
        if key in self.pages:
            self.pages[key].update(status=event['status'], detail=event.get('detail', ''))
            self.render()

    def finish(self, action, result):
        if action == self.pages_action and result.get('ok'):
            device = self.app.selected_device()
            if device and device['serial'] == result.get('serial'):
                self.serial = device['serial']
                self.pages = {page['key']: dict(page, status='Ambiguous' if page.get('ambiguous') else 'Ready',
                                               detail='Duplicate Page name in same group; publishing disabled.'
                                               if page.get('ambiguous') else '') for page in result['pages']}
                self.selected.clear()
                self.group_box.configure(values=['All groups'] + sorted({page['group'] for page in self.pages.values()}))
                self.group.set('All groups')
        elif action == self.publish_action:
            for row in result.get(self.results_key, []):
                self.handle_status(row)
            for page in self.pages.values():
                if page['status'] == 'Publishing':
                    page.update(status='Unknown', detail='Worker stopped unexpectedly. Inspect Page before retrying.')
                elif page['status'] == 'Pending':
                    page.update(status='Skipped', detail='Worker ended before this Page was completed.')
            self.stop_requested = False
        self.render()
