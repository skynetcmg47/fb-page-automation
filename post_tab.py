from tkinter import messagebox, ttk

from reel_tab import ReelTab
from reels import validate_pages
from posts import validate_text


class PostTab(ReelTab):
    pages_action = 'posts_pages'
    publish_action = 'posts_publish'
    stop_type = 'stop_posts'
    results_key = 'post_results'

    def __init__(self, app, parent):
        super().__init__(app, parent)
        self.publish_button.configure(text='Publish Posts')

    def build_editor(self):
        self.text = self.caption
        ttk.Label(self.frame, text='Post text:').grid(row=5, column=0, sticky='w', padx=(0, 8))
        self.text_entry = ttk.Entry(self.frame, textvariable=self.text)
        self.text_entry.grid(row=5, column=1, sticky='ew')
        ttk.Label(self.frame, text='Same text for every selected Page. Links supported; printable ASCII only.\n'
                                   'No video upload. Keep phone unlocked and Business Suite in English.',
                  wraplength=590).grid(row=7, column=0, columnspan=2, sticky='w', pady=(6, 6))

    def editor_controls(self, enabled):
        return ((self.text_entry, enabled),)

    def editor_ready(self):
        try:
            validate_text(self.text.get())
        except RuntimeError:
            return False
        return True

    def publish(self):
        if not self.available():
            return
        request = self.app.device_request(self.publish_action)
        if not request or request['serial'] != self.serial:
            return
        try:
            text = validate_text(self.text.get())
            pages = validate_pages([page for key, page in self.pages.items() if key in self.selected])
        except RuntimeError as error:
            messagebox.showerror('Cannot Publish Posts', str(error), parent=self.root)
            return
        previous = any(self.pages[page['key']]['status'] in ('Published', 'Unknown') for page in pages)
        warning = ('\nWARNING: Selection includes Published/Unknown results. Inspect those Pages first; '
                   'publishing again can create duplicate posts.\n' if previous else '')
        confirmation = (f'Publish immediately to Facebook on {len(pages)} Pages?\n\n'
                        f'Device: {request["serial"]}\nPost text: {text}\n\n'
                        + '\n'.join(f'{page["group"]} / {page["name"]}' for page in pages)
                        + warning + '\n\nSame text for each Page. Facebook only; no ads or video upload.\n'
                        'Keep phone untouched during batch.')
        if not messagebox.askyesno('Confirm Facebook Post Batch', confirmation, default='no', parent=self.root):
            return
        for page in pages:
            self.pages[page['key']].update(status='Pending', detail='')
        self.stop_requested = False
        self.render()
        request.update(text=text, pages=pages)
        self.app.start_worker(request, f'Preparing Post batch for {len(pages)} Pages...')
