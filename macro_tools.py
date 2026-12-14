import json
from pathlib import Path
import shutil
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
import uuid

import start_proxy as proxy


DIRECTORY = Path(__file__).resolve().parent


class RunMacroDialog(simpledialog.Dialog):
    def __init__(self, parent, macro, device):
        self.macro = macro
        self.device = device
        self.inputs = {item['name']: item['value'] for item in macro.get('textInputs', [])}
        self.overrides = {}
        self.active_input = None
        self.result = None
        super().__init__(parent, title='Run Macro')

    def body(self, master):
        master.columnconfigure(0, weight=1)
        ttk.Label(master, text=f'Run "{self.macro["name"]}" on {self.device["model"]} '
                              f'({self.device["serial"]})?', wraplength=560).grid(sticky='w')
        warning = ('Restore original starting screen with empty fields. Existing text is not cleared. '
                   'Actions may submit forms. Stop cannot undo actions already sent to Android.')
        if self.device['serial'] != self.macro['serial']:
            warning += '\nDifferent phone: model, screen, and touchscreen must match. Coordinates are never scaled.'
        ttk.Label(master, text=warning, wraplength=560).grid(sticky='w', pady=8)
        inputs = self.macro.get('textInputs', [])
        if inputs:
            container = ttk.Frame(master)
            container.grid(sticky='nsew')
            container.columnconfigure(2, weight=1)
            self.input_list = tk.Listbox(container, width=13, height=10, exportselection=False)
            self.input_list.grid(row=0, column=0, sticky='ns')
            scrollbar = ttk.Scrollbar(container, orient='vertical', command=self.input_list.yview)
            scrollbar.grid(row=0, column=1, sticky='ns', padx=(0, 8))
            self.input_list.configure(yscrollcommand=scrollbar.set)
            for item in inputs:
                self.input_list.insert('end', item['name'])
            self.editor = tk.Text(container, height=10, width=52, wrap='word', undo=True)
            self.editor.grid(row=0, column=2, sticky='nsew')
            text_scrollbar = ttk.Scrollbar(container, orient='vertical', command=self.editor.yview)
            text_scrollbar.grid(row=0, column=3, sticky='ns')
            self.editor.configure(yscrollcommand=text_scrollbar.set)
            self.input_list.bind('<<ListboxSelect>>', lambda event: self.select_input())
            self.input_list.selection_set(0)
            self.select_input()
            ttk.Label(master, text='Select input to edit. Changes apply to this run only; empty inserts nothing.',
                      wraplength=560).grid(sticky='w', pady=(6, 0))
        else:
            ttk.Label(master, text='No editable text inputs in this recording.').grid(sticky='w', pady=8)
        self.confirmed = tk.BooleanVar(master, value=False)
        ttk.Checkbutton(master, text='Starting screen restored; run these actions on selected phone.',
                        variable=self.confirmed).grid(sticky='w', pady=(10, 0))

    def store_input(self):
        if self.active_input:
            value = self.editor.get('1.0', 'end-1c')
            if value == self.inputs[self.active_input]:
                self.overrides.pop(self.active_input, None)
            else:
                self.overrides[self.active_input] = value

    def select_input(self):
        self.store_input()
        selected = self.input_list.curselection()
        if not selected:
            return
        self.active_input = self.input_list.get(selected[0])
        self.editor.delete('1.0', 'end')
        self.editor.insert('1.0', self.overrides.get(self.active_input, self.inputs[self.active_input]))
        self.editor.edit_reset()

    def validate(self):
        if not self.confirmed.get():
            messagebox.showwarning('Check Starting Screen', 'Confirm starting screen before replay.', parent=self)
            return False
        self.store_input()
        values = self.overrides
        if any(len(value) > 16384 or '\0' in value for value in values.values()):
            messagebox.showerror('Invalid Text', 'Each replacement must contain at most 16384 characters without NUL.', parent=self)
            return False
        self.result = dict(values)
        return True


class MacroTab:
    def __init__(self, app, parent):
        self.app = app
        self.root = app.root
        self.frame = ttk.Frame(parent, padding=8)
        self.process = None
        self.ready = False
        self.loading = False
        self.state = 'attention' if (DIRECTORY / 'macros' / 'session.json').exists() else 'idle'
        self.pending = {}
        self.macros = {}
        self.exiting = False
        self.close_after_save = False
        self.close_on_ready = False
        self.startup_error = None
        self.capture_text = tk.BooleanVar(self.root, value=True)
        self.hint = tk.StringVar(self.root, value='Starting macro engine...')
        self.details = tk.StringVar(self.root, value='Select a macro to inspect or replay.')
        self.build()
        self.timer = self.root.after(0, self.start)

    @property
    def locked(self):
        return self.state != 'idle' or bool(self.pending) or self.loading or self.exiting

    def build(self):
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(3, weight=1)
        ttk.Label(self.frame, textvariable=self.hint, wraplength=650).grid(row=0, sticky='ew', pady=(0, 8))
        controls = ttk.Frame(self.frame)
        controls.grid(row=1, sticky='ew')
        self.record_button = ttk.Button(controls, text='Record', command=self.record)
        self.record_button.pack(side='left', padx=(0, 8))
        self.save_button = ttk.Button(controls, text='Stop & Save', command=self.save)
        self.save_button.pack(side='left', padx=(0, 8))
        self.stop_button = ttk.Button(controls, text='Stop / Discard', command=self.stop)
        self.stop_button.pack(side='left', padx=(0, 8))
        self.reset_button = ttk.Button(controls, text='Reset Recorder', command=self.reset)
        self.reset_button.pack(side='left')
        self.capture_check = ttk.Checkbutton(self.frame, text='Capture editable text using recorder keyboard',
                                             variable=self.capture_text)
        self.capture_check.grid(row=2, sticky='w', pady=8)
        library = ttk.Frame(self.frame)
        library.grid(row=3, sticky='nsew')
        library.rowconfigure(0, weight=1)
        library.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(library, columns=('name', 'duration', 'device', 'screen', 'text'),
                                show='headings', selectmode='browse', height=8)
        for name, title, width in [('name', 'Macro', 190), ('duration', 'Duration', 75),
                                   ('device', 'Phone Model', 125), ('screen', 'Screen', 95), ('text', 'Text', 45)]:
            self.tree.heading(name, text=title)
            self.tree.column(name, width=width, minwidth=40, stretch=name in ('name', 'device'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(library, orient='vertical', command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(library, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=1, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=scrollbar.set, xscrollcommand=horizontal.set)
        self.tree.bind('<<TreeviewSelect>>', lambda event: self.update_controls())
        self.tree.bind('<Double-1>', lambda event: self.run())
        ttk.Label(self.frame, textvariable=self.details, wraplength=650).grid(row=4, sticky='ew', pady=8)
        actions = ttk.Frame(self.frame)
        actions.grid(row=5, sticky='ew')
        self.library_buttons = {}
        for title, callback in [('Run', self.run), ('Rename', self.rename), ('Delete', self.delete),
                                ('Import JSON', self.import_file), ('Export JSON', self.export_file),
                                ('Reload', self.reload)]:
            button = ttk.Button(actions, text=title, command=callback)
            button.pack(side='left', padx=(0, 6))
            self.library_buttons[title] = button
        keyboards = ttk.Frame(self.frame)
        keyboards.grid(row=6, sticky='ew', pady=8)
        self.setup_button = ttk.Button(keyboards, text='Setup Macro Feature', command=self.setup_macro)
        self.setup_button.pack(side='left', padx=(0, 8))
        self.repair_button = ttk.Button(keyboards, text='Repair Keyboard', command=self.repair_keyboard)
        self.repair_button.pack(side='left', padx=(0, 8))
        self.restore_button = ttk.Button(keyboards, text='Restore Previous Keyboard',
                                         command=lambda: self.device_command('restore_keyboard'))
        self.restore_button.pack(side='left')
        ttk.Label(self.frame, text='After phone backup/restore, click Setup Macro Feature. '
                                  'One-finger touch only. Keep phone unlocked and orientation fixed. '
                                  'Saved macros and exports contain plain-text input, including passwords.',
                  wraplength=650).grid(row=7, sticky='ew')

    def start(self):
        self.timer = None
        if self.process or self.app.closed:
            return
        node = shutil.which('node')
        if not node:
            self.hint.set('Macros require Node.js 22.12+. Install Node.js and reopen app; other tools remain available.')
            self.app.update_controls()
            return
        try:
            self.loading = True
            self.startup_error = None
            process = subprocess.Popen([node, str(DIRECTORY / 'macro_engine' / 'worker.mjs')],
                                       cwd=str(DIRECTORY), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='replace',
                                       **proxy.hidden_process_options())
            self.process = process
            threading.Thread(target=self.read_worker, args=(process,), daemon=True).start()
            threading.Thread(target=self.drain_errors, args=(process,), daemon=True).start()
        except OSError:
            self.loading = False
            self.hint.set('Cannot start Node.js macro worker. Check Node.js installation and macro_engine files.')
        self.app.update_controls()

    def read_worker(self, process):
        try:
            for line in process.stdout:
                try:
                    event = json.loads(line)
                    if not isinstance(event, dict) or not isinstance(event.get('type'), str):
                        raise ValueError('Invalid macro event')
                except (ValueError, TypeError):
                    event = {'type': 'diagnostic'}
                self.app.events.put({'type': 'macro', 'process': process, 'event': event})
        except OSError:
            pass
        finally:
            process.stdout.close()
            self.app.events.put({'type': 'macro', 'process': process,
                                 'event': {'type': 'exited', 'code': process.wait()}})

    def drain_errors(self, process):
        try:
            for unused in process.stderr:
                self.app.events.put({'type': 'macro', 'process': process, 'event': {'type': 'diagnostic'}})
        except OSError:
            pass
        finally:
            process.stderr.close()

    def send(self, action, **values):
        if not self.ready or not self.process:
            return False
        request_id = uuid.uuid4().hex
        try:
            request = dict(values, id=request_id, action=action)
            encoded = json.dumps(request, ensure_ascii=True)
            if len(encoded) > 1024 * 1024:
                messagebox.showerror('Macro Request Too Large',
                    'Text replacements exceed 1 MB protocol limit. Shorten replacements and retry.', parent=self.root)
                return False
            self.process.stdin.write(encoded + '\n')
            self.process.stdin.flush()
            self.pending[request_id] = action
            self.app.update_controls()
            return True
        except (OSError, ValueError):
            self.state = 'attention'
            self.hint.set('Macro worker connection lost. Restart app and recover recorder.')
            self.app.update_controls()
            return False

    def device_values(self):
        device = self.app.selected_device()
        if self.app.busy or not device or device['state'] != 'device' or not self.app.adb:
            return None
        return {'serial': device['serial'], 'adb': str(Path(self.app.adb).resolve())}

    def available(self):
        return self.ready and not self.locked and not self.app.busy

    def selected(self):
        selection = self.tree.selection()
        return self.macros.get(selection[0]) if selection else None

    def update_controls(self):
        device_ready = self.device_values() is not None
        idle = self.available()
        selected = self.selected()
        for button, enabled in [(self.setup_button, idle and device_ready),
                                (self.record_button, idle and device_ready),
                                (self.save_button, self.ready and self.state == 'recording' and not self.pending),
                                (self.stop_button, self.ready and self.state in ('starting', 'recording', 'playing')
                                 and 'stop' not in self.pending.values() and not self.exiting),
                                (self.reset_button, self.ready and not self.app.busy and self.state == 'attention' and not self.pending),
                                (self.repair_button, idle and device_ready),
                                (self.restore_button, idle and device_ready)]:
            button.configure(state='normal' if enabled else 'disabled')
        self.capture_check.configure(state='normal' if idle else 'disabled')
        for name, button in self.library_buttons.items():
            enabled = idle and (bool(selected) if name in ('Run', 'Rename', 'Delete', 'Export JSON') else True)
            if name in ('Run', 'Import JSON'):
                enabled = enabled and device_ready
            if name == 'Reload' and not self.process:
                enabled = not self.app.busy
            button.configure(state='normal' if enabled else 'disabled')
        if selected:
            self.details.set(f'Recorded on {selected["model"]} ({selected["serial"]}). '
                             f'{len(selected["textInputs"])} editable text input(s). Defaults stay unchanged during replay.')
        else:
            self.details.set('Select a macro to inspect or replay.' if self.macros else 'No saved macros. Record actions or import compatible JSON.')

    def keyboard_consent(self):
        return messagebox.askyesno('Recorder Keyboard',
            'Editable text requires installing and selecting Android Tools Recorder Keyboard on selected phone. '
            'It can capture typed text, including passwords. Macros store captured text locally in plain text. '
            'Previous keyboard is restored after session unless changed manually.\n\n'
            'Allow recorder keyboard for this session?', parent=self.root)

    def record(self):
        values = self.device_values()
        if not self.available() or not values:
            return
        if self.capture_text.get() and not self.keyboard_consent():
            return
        self.send('begin', captureText=self.capture_text.get(), **values)

    def save(self):
        if self.state != 'recording' or self.pending:
            return False
        name = simpledialog.askstring('Save Macro', 'Macro name (1-64 characters):', parent=self.root)
        if name is None:
            return False
        return self.send('save', name=name)

    def stop(self):
        if self.state == 'recording' and not messagebox.askyesno('Discard Recording',
                'Discard current recording without saving?', parent=self.root):
            return
        if self.state == 'playing' and not messagebox.askyesno('Stop Replay',
                'Stop future actions? Already-sent actions may still finish or submit forms. '
                'Inspect phone before resetting recorder.', parent=self.root):
            return
        self.send('stop')

    def reset(self):
        if self.app.busy:
            return
        if messagebox.askyesno('Reset Recorder',
                'Inspect phone for completed actions first. Reconnect original phone. '
                'Reset stops owned helpers, clears scheduled text, and restores previous keyboard when still selected.\n\n'
                'Reset recorder now?', parent=self.root):
            self.send('reset')

    def run(self):
        macro = self.selected()
        values = self.device_values()
        if not self.available() or not macro or not values:
            return
        dialog = RunMacroDialog(self.root, macro, self.app.selected_device())
        if dialog.result is not None:
            if macro.get('requiresKeyboard', bool(macro['textInputs'])) and not self.keyboard_consent():
                return
            self.send('play', macroId=macro['id'], data=dialog.result, **values)

    def rename(self):
        macro = self.selected()
        if self.available() and macro:
            name = simpledialog.askstring('Rename Macro', 'Macro name (1-64 characters):',
                                          initialvalue=macro['name'], parent=self.root)
            if name is not None:
                self.send('rename', macroId=macro['id'], name=name)

    def delete(self):
        macro = self.selected()
        if self.available() and macro and messagebox.askyesno('Delete Macro',
                f'Permanently delete "{macro["name"]}" from this library? Exported copies are kept.', parent=self.root):
            self.send('delete', macroId=macro['id'])

    def import_file(self):
        values = self.device_values()
        if not self.available() or not values:
            return
        filename = filedialog.askopenfilename(parent=self.root, title='Import Simulator Recording',
                                              filetypes=[('Simulator JSON', '*.json')])
        if not filename:
            return
        if not messagebox.askyesno('Import Recording',
                'Import only trusted simulator JSON. Recordings can contain private text and submit forms. '
                'Selected phone must have matching screen, orientation, and touchscreen. Native LDPlayer .record files are unsupported.\n\n'
                'Import this recording?', parent=self.root):
            return
        name = simpledialog.askstring('Import Macro', 'Library name (1-64 characters):',
                                      initialvalue=Path(filename).stem[:64], parent=self.root)
        if name is not None:
            self.send('import', filename=filename, name=name, **values)

    def export_file(self):
        macro = self.selected()
        if not self.available() or not macro:
            return
        filename = filedialog.asksaveasfilename(parent=self.root, title='Export Macro (Contains Plain-Text Inputs)',
                                               initialfile='macro.json', defaultextension='.json',
                                               filetypes=[('Simulator JSON', '*.json')])
        if filename:
            self.send('export', macroId=macro['id'], filename=filename)

    def reload(self):
        if not self.process:
            self.start()
        elif self.available():
            self.send('list')

    def device_command(self, action):
        values = self.device_values()
        if self.available() and values:
            self.send(action, **values)

    def repair_keyboard(self):
        if self.available() and self.keyboard_consent():
            self.device_command('repair_keyboard')

    def setup_macro(self):
        values = self.device_values()
        if not self.available() or not values:
            return
        device = self.app.selected_device()
        if not messagebox.askyesno('Setup Macro Feature',
                f'Set up macros on {device["model"]} ({device["serial"]})?\n\n'
                'Reinstall bundled Android Tools Recorder Keyboard and verify recorder/replay helpers. '
                'The keyboard is selected temporarily and can capture typed text, including passwords. '
                'Do not type during setup. Previous keyboard settings are restored afterward.\n\n'
                'Keep phone unlocked and release all touches and keys. Setup sends no test gestures or text. '
                'Root and security permissions are unchanged. Other apps and proxy/VPN settings are untouched. '
                'USB debugging must already be enabled and authorized. '
                'Rerun after Michanger backup/restore; no test app is needed.', parent=self.root):
            return
        self.send('setup', **values)

    def handle_event(self, envelope):
        if envelope['process'] is not self.process:
            return
        event = envelope['event']
        kind = event['type']
        if kind == 'ready':
            self.ready = True
            self.loading = False
            if self.close_on_ready:
                self.close_on_ready = False
                self.root.after(0, self.app.close)
        elif kind == 'state':
            self.state = event['state']
            self.hint.set(event['message'])
            self.app.status.set(event['message'])
            self.app.append_log(event['message'])
        elif kind == 'library':
            selected = self.selected()
            children = self.tree.get_children()
            if children:
                self.tree.delete(*children)
            self.macros = {macro['id']: macro for macro in event['macros']}
            for macro in event['macros']:
                self.tree.insert('', 'end', iid=macro['id'], values=(macro['name'],
                    f'{macro["durationMs"] / 1000:.1f}s', macro['model'],
                    f'{macro["width"]}x{macro["height"]}', len(macro['textInputs'])))
            if selected and selected['id'] in self.macros:
                self.tree.selection_set(selected['id'])
            for error in event.get('errors', []):
                self.app.append_log(error)
        elif kind == 'log':
            self.app.append_log(event['message'])
        elif kind == 'result':
            action = self.pending.pop(event.get('id'), None)
            if not event['ok']:
                self.close_after_save = False
                self.app.append_log(event['message'])
                if action == 'shutdown':
                    self.exiting = False
                    if messagebox.askyesno('Phone Cleanup Failed',
                            'Cleanup could not finish. Close anyway and keep recovery marker? '
                            'Reconnect original phone and Reset Recorder next launch. '
                            'Inspect phone for actions or text that may already have completed.', parent=self.root):
                        self.exiting = True
                        self.process.terminate()
                    else:
                        messagebox.showerror('Macro Operation Failed', event['message'], parent=self.root)
                else:
                    messagebox.showerror('Macro Operation Failed', event['message'], parent=self.root)
            elif self.close_after_save and action == 'save':
                self.close_after_save = False
                self.root.after(0, self.app.close)
            elif action == 'export':
                self.hint.set('Macro exported. Export contains plain-text inputs; keep it private.')
            elif action == 'setup':
                messagebox.showinfo('Macro Setup Complete', self.hint.get(), parent=self.root)
        elif kind == 'fatal':
            self.ready = False
            self.loading = False
            self.startup_error = event['message']
            self.hint.set(event['message'])
            self.app.append_log(event['message'])
        elif kind == 'exited':
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
            self.process = None
            self.ready = False
            self.loading = False
            self.pending.clear()
            self.state = 'attention' if (DIRECTORY / 'macros' / 'session.json').exists() else 'idle'
            if self.exiting or self.close_on_ready:
                self.close_on_ready = False
                self.root.after(0, self.app.close)
            elif event['code'] != 0 or self.state == 'attention':
                self.hint.set(self.startup_error or 'Macro worker stopped. Check Node.js 22.12+ and engine files, '
                              'then Reload and Reset Recorder if needed.')
                self.app.append_log(self.hint.get())
        elif kind == 'diagnostic':
            self.app.append_log('Macro worker returned diagnostic output; text omitted to protect private inputs.')
        self.app.update_controls()

    def request_close(self):
        if not self.process:
            return True
        if self.exiting:
            return False
        if not self.ready:
            if self.loading:
                self.close_on_ready = True
                self.hint.set('Macro engine starting. Window will close after safe startup/cleanup.')
                return False
            return True
        if self.state == 'recording' and not self.pending:
            choice = messagebox.askyesnocancel('Recording Active',
                'Save recording before closing?\n\nYes: name and save recording.\nNo: discard recording and close.\nCancel: keep recording.',
                parent=self.root)
            if choice is None:
                return False
            if choice:
                self.close_after_save = True
                if not self.save():
                    self.close_after_save = False
                return False
        elif self.state != 'idle' or self.pending:
            if not messagebox.askyesno('Macro Session Active',
                    'Stop session and close after cleanup? Unsaved recording will be discarded. '
                    'Already-sent actions may still finish or submit forms.', parent=self.root):
                return False
        self.exiting = True
        if not self.send('shutdown'):
            self.exiting = False
        return False

    def on_destroy(self):
        if self.timer:
            self.root.after_cancel(self.timer)
            self.timer = None
        if self.process and self.process.stdin:
            try:
                self.process.stdin.close()
            except OSError:
                pass
