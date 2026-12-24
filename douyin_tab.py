from datetime import datetime, timezone
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import uuid

import douyin_pages
from video_processor.desktop import open_directory
from douyin_queue import MAX_COMMAND_BYTES, can_continue_job, load_session, parse_sources, source_identity
from reel_tab import ReelTab
from reels import validate_caption, validate_comment, validate_pages


class DouyinTab(ReelTab):
    pages_action = 'douyin_pages'
    publish_action = 'douyin_publish'
    stop_type = 'stop_douyin'
    results_key = 'douyin_results'

    def __init__(self, app, parent):
        self.jobs = {}
        self.session_id = None
        self.pending_appends = {}
        self.session_request = None
        self.pages_device = None
        self.pages_loaded_at = None
        self.pages_from_storage = False
        self.pages_warning = ''
        super().__init__(app, parent)
        self.publish_button.configure(text='Start Douyin Queue')
        self.stop_button.configure(text='Stop Session')
        self.continue_button = ttk.Button(self.stop_button.master, text='Continue Remaining Jobs',
                                          command=self.continue_session, state='disabled')
        self.continue_button.pack(side='left', padx=(8, 0))
        self.tree.configure(columns=('selected', 'name', 'group', 'status', 'comment'), height=3)
        self.tree.heading('selected', text='Run')
        self.tree.column('selected', width=40, minwidth=40, stretch=False)
        self.tree.heading('comment', text='Comment')
        self.tree.column('comment', width=105, minwidth=80)
        self.all_pages_button = ttk.Button(self.all_button.master, text='Select All Pages', command=self.select_all)
        self.all_pages_button.grid(row=0, column=2, padx=(6, 0))
        self.all_button.grid_configure(column=3)
        self.clear_button.grid_configure(column=4)
        for child in self.frame.winfo_children():
            if isinstance(child, ttk.Label) and str(child.grid_info().get('row')) == '4':
                child.grid_remove()
        self.tree.bind('<Button-1>', self.toggle_checkbox)
        self.tree.bind('<space>', self.toggle_checkbox)
        self.tree.bind('<Double-1>', self.double_click)
        self.comment.trace_add('write', lambda *arguments: self.update_controls())
        self.comment_mode.trace_add('write', lambda *arguments: self.update_controls())
        self.source.trace_add('write', self.source_changed)

    def build_editor(self):
        self.source = self.video
        self.comment = tk.StringVar(self.root)
        self.comment_mode = tk.StringVar(self.root, value='Manual')
        self.job_directory = tk.StringVar(self.root)
        self.queue_summary = tk.StringVar(self.root, value='Queue: paste one video link/share text per line.')
        ttk.Label(self.frame, text='Douyin links:').grid(row=5, column=0, sticky='nw', padx=(0, 8))
        sources = ttk.Frame(self.frame)
        sources.grid(row=5, column=1, sticky='ew')
        sources.columnconfigure(0, weight=1)
        self.source_entry = tk.Text(sources, height=2, width=20, wrap='word', undo=True)
        self.source_entry.grid(row=0, column=0, sticky='ew')
        scrollbar = ttk.Scrollbar(sources, orient='vertical', command=self.source_entry.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        self.source_entry.configure(yscrollcommand=scrollbar.set)
        self.source_entry.bind('<<Modified>>', self.source_edited)
        self.add_button = ttk.Button(sources, text='Add to Queue', command=self.append_sources)
        self.add_button.grid(row=0, column=2, sticky='se', padx=(6, 0))
        ttk.Label(self.frame, text='Reel title / caption:').grid(row=6, column=0, sticky='w', pady=(6, 0))
        self.caption_entry = ttk.Entry(self.frame, textvariable=self.caption)
        self.caption_entry.grid(row=6, column=1, sticky='ew', pady=(6, 0))
        editor = ttk.Frame(self.frame)
        editor.grid(row=7, column=0, columnspan=2, sticky='ew', pady=(6, 6))
        editor.columnconfigure(1, weight=1)
        self.mode_box = ttk.Combobox(editor, textvariable=self.comment_mode,
                                     values=('None', 'Manual', 'Auto Link'), width=12, state='readonly')
        self.mode_box.grid(row=0, column=0, sticky='w', padx=(0, 8))
        self.comment_entry = ttk.Entry(editor, textvariable=self.comment)
        self.comment_entry.grid(row=0, column=1, sticky='ew')
        ttk.Label(editor, text='One video per Page, rotating. Auto Link: fresh URL per Reel. Empty queue waits.',
                  wraplength=550).grid(row=1, column=0, columnspan=2, sticky='w', pady=(5, 0))
        output = ttk.Frame(editor)
        output.grid(row=2, column=0, columnspan=2, sticky='ew', pady=(5, 0))
        output.columnconfigure(2, weight=1)
        self.output_button = ttk.Button(output, text='Open Job Folder', command=self.open_output)
        self.output_button.grid(row=2, column=0, sticky='w', pady=(5, 0))
        self.restore_button = ttk.Button(output, text='Load Stopped Session', command=self.restore_session)
        self.restore_button.grid(row=2, column=1, sticky='w', padx=(6, 6), pady=(5, 0))
        ttk.Label(output, textvariable=self.job_directory, width=1, anchor='w').grid(
            row=2, column=2, sticky='ew', pady=(5, 0))
        queue = ttk.Frame(self.frame)
        queue.grid(row=9, column=0, columnspan=2, sticky='nsew', pady=(5, 0))
        queue.columnconfigure(0, weight=1)
        queue.rowconfigure(1, weight=1)
        self.frame.rowconfigure(9, weight=1)
        ttk.Label(queue, textvariable=self.queue_summary).grid(row=0, column=0, columnspan=2, sticky='w')
        self.queue_tree = ttk.Treeview(queue, columns=('source', 'page', 'status', 'comment'),
                                       show='headings', height=3)
        for column, title, width in (('source', 'Douyin source', 200), ('page', 'Assigned Page', 160),
                                     ('status', 'Reel', 90), ('comment', 'Comment', 85)):
            self.queue_tree.heading(column, text=title)
            self.queue_tree.column(column, width=width, minwidth=50)
        self.queue_tree.grid(row=1, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(queue, orient='vertical', command=self.queue_tree.yview)
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.queue_tree.configure(yscrollcommand=scrollbar.set)
        self.queue_tree.bind('<Double-1>', self.show_job_detail)

    def source_changed(self, *arguments):
        text = self.source.get()
        if self.source_entry.get('1.0', 'end-1c') != text:
            state = str(self.source_entry['state'])
            self.source_entry.configure(state='normal')
            self.source_entry.delete('1.0', 'end')
            self.source_entry.insert('1.0', text)
            self.source_entry.edit_modified(False)
            self.source_entry.configure(state=state)
        self.update_controls()

    def source_edited(self, event=None):
        if self.source_entry.edit_modified():
            self.source_entry.edit_modified(False)
            self.source.set(self.source_entry.get('1.0', 'end-1c'))

    def editor_controls(self, enabled):
        live = self.running and not self.stop_requested
        return ((self.source_entry, enabled or live), (self.caption_entry, enabled),
                (self.comment_entry, enabled and self.comment_mode.get() == 'Manual'),
                (self.add_button, live and bool(self.source.get().strip()) and not self.pending_appends),
                (self.restore_button, enabled),
                (self.output_button, bool(self.job_directory.get())))

    def update_controls(self):
        self.restore_pages_for_device()
        super().update_controls()
        device = self.app.selected_device()
        serial = device['serial'] if device and device['state'] == 'device' else None
        self.load_button.configure(text='Reload Pages' if serial and self.serial == serial else 'Load Pages')
        if self.pages_warning:
            hint = self.pages_warning
        elif self.pages_loaded_at:
            timestamp = datetime.fromisoformat(self.pages_loaded_at).astimezone(timezone.utc)
            source = 'Restored' if self.pages_from_storage else 'Saved'
            hint = f'{source} {timestamp:%Y-%m-%d %H:%M UTC}. Reload after account changes.'
        else:
            hint = 'Load Pages to save list for this phone.'
        self.summary.set(f'{len(self.pages)} Pages; {len(self.visible)} visible; '
                         f'{len(self.selected)} selected. {hint}')
        self.mode_box.configure(state='readonly' if self.available() else 'disabled')
        self.tree.configure(selectmode='none')
        if hasattr(self, 'all_pages_button'):
            self.all_pages_button.configure(state='normal' if self.available() and self.pages else 'disabled')
        if hasattr(self, 'continue_button'):
            device = self.app.selected_device()
            ready = (self.available() and self.session_request and device and device['state'] == 'device'
                     and device['serial'] == self.session_request['serial'] and self.remaining_jobs())
            self.continue_button.configure(state='normal' if ready else 'disabled')

    def pages_storage_warning(self, message, error):
        self.pages_warning = message
        self.app.append_log(f'Douyin Pages: {message} {error}')

    def restore_pages_for_device(self):
        device = self.app.selected_device()
        serial = device['serial'] if device and device['state'] == 'device' else None
        if serial == self.pages_device:
            return
        self.pages_device = serial
        self.pages_loaded_at = None
        self.pages_from_storage = False
        self.pages_warning = ''
        self.serial = None
        self.pages.clear()
        self.selected.clear()
        self.group_box.configure(values=['All groups'])
        self.group.set('All groups')
        if serial:
            try:
                saved = douyin_pages.load_pages(serial)
            except (OSError, ValueError) as error:
                self.pages_storage_warning('Saved Pages unavailable. Click Load Pages to reload.', error)
            else:
                if saved is not None:
                    self.pages_loaded_at = saved['loaded_at']
                    self.pages_from_storage = True
                    super().finish(self.pages_action, dict(ok=True, serial=serial, pages=saved['pages']))

    def load_pages(self):
        if not self.available():
            return
        request = self.app.device_request(self.pages_action)
        if request:
            self.app.start_worker(request, 'Loading Business Suite Pages. Keep phone unlocked...')

    def remaining_jobs(self):
        return [job for job in self.jobs.values()
                if job.get('session_id') == self.session_id and can_continue_job(job)]

    def continue_session(self):
        if not self.available() or not self.session_request or not self.remaining_jobs():
            return
        request = self.app.device_request(self.publish_action)
        if not request or request['serial'] != self.session_request['serial']:
            return
        if not messagebox.askyesno('Continue Remaining Douyin Jobs',
                f'Continue {len(self.remaining_jobs())} unstarted jobs with their original videos and Pages?\n\n'
                'First inspect the last failed/Unknown job and return Meta Business Suite to Home. '
                'The worker will verify Home before continuing.\n\n'
                'Published, Failed and Unknown jobs will not be retried. '
                'Original caption, comment mode and keyboard permission remain unchanged; '
                'edits in the form are not used.\n\n'
                'Continuing publishes the remaining Reels immediately. Keep the phone untouched.',
                default='no', parent=self.root):
            return
        request.update(session_id=self.session_id, resume_session=True)
        self.stop_requested = False
        self.pending_appends.clear()
        self.app.start_worker(request, 'Checking Home before continuing remaining Douyin jobs...')

    def restore_session(self):
        if not self.available():
            return
        request = self.app.device_request(self.publish_action)
        if not request:
            return
        import douyin
        filename = filedialog.askopenfilename(parent=self.root, title='Load Stopped Douyin Session',
            initialdir=str(douyin.JOB_ROOT), filetypes=[('Session JSON', 'session.json')])
        if not filename:
            return
        try:
            path = Path(filename).resolve()
            session_id = uuid.UUID(path.parent.name).hex
            if path != (douyin.JOB_ROOT / session_id / 'session.json').resolve():
                raise RuntimeError('Choose session.json inside the original Douyin job folder.')
            saved = load_session(session_id, request['serial'])
            if not any(can_continue_job(job) for job in saved['jobs']):
                raise RuntimeError('No safely unstarted jobs remain in this session.')
        except (RuntimeError, ValueError) as error:
            messagebox.showerror('Cannot Load Douyin Session', str(error), parent=self.root)
            return
        self.session_id = session_id
        self.session_request = dict(saved['settings'])
        self.pending_appends.clear()
        for job in saved['jobs']:
            self.update_job(job)
        self.job_directory.set(str(path.parent))
        self.queue_summary.set(f'{len(self.remaining_jobs())} unstarted jobs loaded. Return phone to Home, then Continue.')
        self.update_controls()

    def editor_ready(self):
        try:
            sources, errors = parse_sources(self.source.get())
            if not sources:
                return False
            validate_caption(self.caption.get())
            if self.comment_mode.get() == 'Manual':
                validate_comment(self.comment.get())
        except (RuntimeError, ValueError):
            return False
        return True

    def on_selection(self, event=None):
        pass

    def select_all(self):
        if self.available():
            self.selected.update(key for key, page in self.pages.items() if not page.get('ambiguous'))
            self.render()

    def toggle_checkbox(self, event):
        if not self.available():
            return 'break'
        keyboard = event.keysym == 'space'
        row = self.tree.focus() if keyboard else self.tree.identify_row(event.y)
        if not keyboard and self.tree.identify_column(event.x) != '#1':
            return
        key = self.visible.get(row)
        if key and not self.pages[key].get('ambiguous'):
            if key in self.selected:
                self.selected.remove(key)
            else:
                self.selected.add(key)
            self.render()
            self.tree.focus(row)
        return 'break'

    def double_click(self, event):
        if self.tree.identify_column(event.x) != '#1':
            self.show_detail(event)
        return 'break'

    def render(self):
        super().render()
        for row, key in self.visible.items():
            self.tree.item(row, values=self.page_values(key))

    def page_values(self, key):
        page = self.pages[key]
        mark = '-' if page.get('ambiguous') else '\u2611' if key in self.selected else '\u2610'
        return (mark, page['name'], page['group'], page['status'], page.get('comment_status', 'Not requested'))

    def update_job(self, job):
        job_id = job['job_id']
        self.jobs.setdefault(job_id, {}).update(job)
        row = self.jobs[job_id]
        values = (row['source'], row['group'] + ' / ' + row['name'], row['status'], row['comment_status'])
        if self.queue_tree.exists(job_id):
            self.queue_tree.item(job_id, values=values)
        else:
            self.queue_tree.insert('', 'end', iid=job_id, values=values)

    def show_job_detail(self, event=None):
        row = self.queue_tree.identify_row(event.y) if event is not None else self.queue_tree.focus()
        if row in self.jobs:
            messagebox.showinfo('Douyin Video Result', json.dumps(self.jobs[row], indent=2), parent=self.root)

    def handle_queue(self, event):
        if event.get('session_id') != self.session_id:
            return
        for job in event.get('jobs', []):
            if job['job_id'] not in self.jobs or event.get('state') == 'restored':
                self.update_job(job)
        if event.get('state') == 'waiting':
            self.queue_summary.set('Waiting for more links. Paste links and Add to Queue, or Stop Session.')
        else:
            for error in event.get('errors', []):
                self.app.append_log(error)
            self.queue_summary.set(f'{len(event.get("jobs", []))} added; {event.get("duplicates", 0)} repeats skipped; '
                                   f'{len(event.get("errors", []))} invalid. {len(self.jobs)} total jobs.')
            text = self.pending_appends.pop(event.get('command_id'), None)
            if text is not None and self.source.get() == text and not event.get('errors'):
                self.source.set('')
        self.update_controls()

    def append_sources(self):
        if not self.running or self.stop_requested or self.pending_appends or not self.app.process:
            return
        text = self.source.get()
        command_id = uuid.uuid4().hex
        command = json.dumps(dict(type='add_douyin_sources', session_id=self.session_id,
                                  command_id=command_id, sources=text)) + '\n'
        if len(command.encode('utf-8')) > MAX_COMMAND_BYTES:
            messagebox.showerror('Too Many Links', 'Paste smaller batches (maximum 1 MiB per addition).', parent=self.root)
            return
        try:
            self.app.process.stdin.write(command)
            self.app.process.stdin.flush()
        except (OSError, ValueError):
            self.app.append_log('Queue addition could not be sent. Links remain in input.')
            return
        self.pending_appends[command_id] = text
        self.update_controls()

    def show_detail(self, event=None):
        row = self.tree.identify_row(event.y) if event is not None else self.tree.focus()
        key = self.visible.get(row)
        if key:
            page = self.pages[key]
            messagebox.showinfo('Douyin Reel Result', f'{page["group"]} / {page["name"]}\n'
                f'Reel: {page["status"]}\n{page.get("detail", "")}\n\n'
                f'Comment: {page.get("comment_status", "Not requested")}\n{page.get("comment_detail", "")}',
                parent=self.root)

    def publish(self):
        if not self.available():
            return
        request = self.app.device_request(self.publish_action)
        if not request or request['serial'] != self.serial:
            return
        try:
            sources, errors = parse_sources(self.source.get())
            sources = list({source_identity(source): source for source in sources}.values())
            if not sources:
                raise RuntimeError('Enter at least one valid Douyin video link.')
            caption = validate_caption(self.caption.get())
            mode = self.comment_mode.get()
            comment = validate_comment(self.comment.get()) if mode == 'Manual' else ''
            pages = validate_pages([page for key, page in self.pages.items() if key in self.selected])
        except (RuntimeError, ValueError) as error:
            messagebox.showerror('Cannot Publish Douyin Reels', str(error), parent=self.root)
            return
        for error in errors:
            self.app.append_log(error)
        previous = any(self.pages[page['key']]['status'] in ('Published', 'Unknown') for page in pages)
        warning = ('\nWARNING: Published/Unknown results selected. Inspect Pages before retrying; '
                   'this run can create duplicate Reels or comments.\n' if previous else '')
        confirmation = (f'Queue {len(sources)} videos across {len(pages)} Facebook Pages?\n'
                        'Each video goes to one Page, rotating in listed order.\n\n'
                        f'Device: {request["serial"]}\nCaption: {caption}\n'
                        f'Comment mode: {mode}\nPage comment: {comment or "(none)"}\n'
                        f'{len(errors)} invalid lines skipped; see log.\n\n'
                        + '\n'.join(sources[:10]) + ('\n... more sources' if len(sources) > 10 else '') + '\n\n'
                        + '\n'.join(f'{page["group"]} / {page["name"]}' for page in pages[:20])
                        + ('\n... more Pages' if len(pages) > 20 else '')
                        + warning + '\n\nSession waits for more links until stopped. '
                        'Auto Link generates a fresh URL for https://readmore24.online/nbwt4d per published Reel. '
                        'Cleaning removes tags and known encoder SEI only; '
                        'no invisible-watermark guarantee. After each verified publish and comment attempt, '
                        'phone video, gallery entry, empty import album and PC video copies are removed. '
                        'Only 3 newest sessions are kept; older stopped sessions cannot continue. '
                        'Keep phone untouched until finished.')
        if not messagebox.askyesno('Confirm Douyin Reel Batch', confirmation, default='no', parent=self.root):
            return
        allow_unicode_keyboard = False
        if any(any(ord(character) > 126 for character in page['name']) for page in pages):
            allow_unicode_keyboard = messagebox.askyesno('Unicode Page Search',
                'Page search will first try an unchanged ASCII part of each name and verify the full Page identity.\n\n'
                'If that cannot uniquely identify a Page, allow temporary installation/enabling and selection of '
                'Android Tools Recorder Keyboard for Unicode search? This keyboard can access typed text, '
                'including passwords. The previous keyboard is restored after each search input unless you change it manually.\n\n'
                'Choose No to keep ASCII search only. No keyboard settings change without consent.',
                default='no', parent=self.root)
        for page in pages:
            self.pages[page['key']].update(status='Pending', detail='',
                comment_status='Pending' if comment or mode == 'Auto Link' else 'Not requested', comment_detail='')
        self.job_directory.set('')
        self.stop_requested = False
        self.session_id = uuid.uuid4().hex
        self.pending_appends = {'initial': self.source.get()}
        self.render()
        request.update(source=sources[0], sources=sources, caption=caption, comment=comment,
                       comment_mode=mode, pages=pages, session_id=self.session_id,
                       allow_unicode_keyboard=allow_unicode_keyboard)
        self.session_request = dict(request)
        self.app.start_worker(request, 'Starting live Douyin queue...')

    def handle_status(self, event):
        if event.get('job_id'):
            self.update_job(event)
        key = event.get('key')
        if key in self.pages:
            self.pages[key].update({field: event[field] for field in
                ('status', 'detail', 'comment_status', 'comment_detail') if field in event})
            row = next((row for row, page_key in self.visible.items() if page_key == key), None)
            if row is not None:
                self.tree.item(row, values=self.page_values(key))

    def finish(self, action, result):
        if action == self.pages_action and result.get('ok'):
            device = self.app.selected_device()
            current = device and device['state'] == 'device' and device['serial'] == result.get('serial')
            if current:
                self.pages_device = device['serial']
                self.pages_loaded_at = None
                self.pages_from_storage = False
                self.pages_warning = ''
            try:
                saved = douyin_pages.save_pages(result.get('serial'), result['pages'])
            except (OSError, ValueError) as error:
                message = 'Pages loaded but not saved. Check storage permissions, then Reload Pages.'
                if current:
                    self.pages_storage_warning(message, error)
                else:
                    self.app.append_log(f'Douyin Pages: {message} {error}')
            else:
                if current:
                    self.pages_loaded_at = saved['loaded_at']
        if action == self.publish_action and result.get('job_directory'):
            self.job_directory.set(result['job_directory'])
        if action != self.publish_action:
            super().finish(action, result)
        if action == self.publish_action:
            for row in result.get(self.results_key, []):
                self.handle_status(row)
            for job in self.jobs.values():
                if job.get('session_id') != self.session_id:
                    continue
                if job['status'] == 'Publishing':
                    job.update(status='Unknown', detail='Worker stopped during publication. Inspect Page before retrying.')
                elif job['status'] in ('Queued', 'Preparing', 'Pending'):
                    job.update(status='Skipped', resume_eligible=can_continue_job(job),
                               detail='Worker ended before publication.')
                if job['comment_status'] in ('Pending', 'Posting'):
                    job['comment_status'] = 'Unknown' if job['comment_status'] == 'Posting' else 'Skipped'
                self.update_job(job)
            for page in self.pages.values():
                if page['status'] == 'Publishing':
                    page.update(status='Unknown', detail='Worker stopped. Inspect Page before retrying.')
                elif page['status'] == 'Pending':
                    page.update(status='Skipped', detail='Worker ended before publication.')
                if page.get('comment_status') == 'Posting':
                    page.update(comment_status='Unknown', comment_detail='Worker stopped. Inspect Reel before retrying.')
                elif page.get('comment_status') == 'Pending':
                    page.update(comment_status='Skipped', comment_detail='Worker ended before comment submission.')
            self.pending_appends.clear()
            self.stop_requested = False
            self.queue_summary.set(f'Session ended. {len(self.remaining_jobs())} unstarted jobs can continue; '
                                   'double-click job for details.')
            self.render()

    def open_output(self):
        directory = Path(self.job_directory.get())
        if self.job_directory.get() and directory.is_dir():
            try:
                open_directory(directory)
            except OSError as error:
                messagebox.showerror('Cannot Open Job Folder', str(error), parent=self.root)
