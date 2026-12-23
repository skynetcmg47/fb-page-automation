import argparse
import json
import subprocess
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from android_tools import AndroidToolsApp
from start_proxy import find_adb, hidden_process_options


def main():
    parser = argparse.ArgumentParser(description='Opt-in Tk UI acceptance against an authorized phone and offline verifier.')
    parser.add_argument('--serial', required=True)
    arguments = parser.parse_args()
    directory = Path(__file__).resolve().parent.parent
    folder = Path(tempfile.mkdtemp(prefix='android-macro-ui-live-'))
    library = folder / 'macros'
    adb = Path(find_adb())
    application = 'local.androidtools.macroverify'
    results = []

    def shell(*values):
        return subprocess.run([str(adb), '-s', arguments.serial, 'shell', *values], check=True,
                              capture_output=True, text=True, encoding='utf-8', timeout=30,
                              **hidden_process_options()).stdout

    original = {key: shell('settings', 'get', 'secure', key).strip() for key in
                ['default_input_method', 'enabled_input_methods', 'selected_input_method_subtype']}
    seed = '''
import {PhoneAdb} from './macro_engine/device.js';
import {MacroStore} from './macro_engine/storage.js';
import path from 'node:path';
const adb=new PhoneAdb({executable:process.argv[1],serial:process.argv[2],assets:path.resolve('tools/macros'),marker:{helpers:[]},persist:async()=>{}});
await adb.shell(['am','start','-W','-n','local.androidtools.macroverify/.VerifyActivity']);
const device=await adb.context();
const model=(await adb.shell(['getprop','ro.product.model'])).trim();
const store=new MacroStore(process.argv[3]);await store.init();
const macros=[];
for(const [name,x,y,durationMs] of [['UI tap',150,258,70],['UI long hold',900,380,8000]]){
macros.push(await store.save({version:1,complete:true,recordedAt:new Date().toISOString(),device,gestures:[{startMs:0,durationMs,points:[{x,y,atMs:0},{x,y,atMs:durationMs}]}]},name,model));
}
console.log(JSON.stringify(macros));
'''
    completed = subprocess.run(['node', '--input-type=module', '-e', seed, str(adb), arguments.serial, str(library)],
                               cwd=directory, check=True, capture_output=True, text=True, timeout=30,
                               **hidden_process_options())
    entries = json.loads(completed.stdout)
    engine = folder / 'macro_engine'
    engine.mkdir()
    worker = (directory / 'macro_engine/worker.mjs').as_uri()
    (engine / 'worker.mjs').write_text(
        f'import {{runWorker}} from {json.dumps(worker)}; await runWorker('
        + json.dumps({'root': str(library), 'assets': str(directory / 'tools/macros')}) + ');\n', encoding='utf-8')
    errors = []

    def reset_screen():
        shell('am', 'force-stop', application)
        shell('am', 'start', '-W', '-n', application + '/.VerifyActivity')
        time.sleep(0.4)
        focus = next((line for line in shell('dumpsys', 'window').splitlines() if 'mCurrentFocus=' in line), '')
        if application not in focus:
            raise RuntimeError('Offline verifier is not foreground. Unlock phone before live acceptance.')

    def trace():
        return json.loads(shell('run-as', application, 'cat', 'files/trace.json'))

    def record_result(name):
        results.append({'name': name, 'status': 'PASS'})
        print('PASS ' + name, flush=True)

    def run_window(close_recording=False):
        root = tk.Tk()
        root.withdraw()
        app = AndroidToolsApp(root)
        tab = app.macro_tab

        def wait_for(predicate, timeout=40):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if not app.closed:
                    root.update()
                if predicate():
                    return
                time.sleep(0.025)
            raise RuntimeError('UI timeout: ' + tab.hint.get())

        try:
            wait_for(lambda: tab.ready and not app.busy and app.selected_device() is not None)
            assert app.selected_device()['serial'] == arguments.serial
            app.notebook.select(tab.frame)
            record_result('Real UI discovers phone and starts isolated real worker')
            if not close_recording:
                reset_screen()
                before_setup = trace()
                tab.setup_button.invoke()
                assert 'setup' in tab.pending.values()
                assert str(tab.setup_button['state']) == 'disabled'
                assert str(app.proxy_button['state']) == 'disabled'
                wait_for(lambda: not tab.pending, timeout=90)
                assert tab.state == 'idle', tab.hint.get()
                assert 'Macro setup complete' in tab.hint.get(), tab.hint.get()
                assert trace() == before_setup, 'Setup injected unexpected input'
                for key, value in original.items():
                    assert shell('settings', 'get', 'secure', key).strip() == value, key
                assert not (library / 'session.json').exists()
                assert str(tab.setup_button['state']) == 'normal'
                record_result('Setup Macro Feature button verifies real helpers without input and restores settings')
                shell('settings', 'delete', 'secure', 'selected_input_method_subtype')
                try:
                    tab.setup_button.invoke()
                    wait_for(lambda: not tab.pending, timeout=90)
                    assert tab.state == 'idle', tab.hint.get()
                    assert 'Macro setup complete' in tab.hint.get(), tab.hint.get()
                    assert shell('settings', 'get', 'secure', 'selected_input_method_subtype').strip() == 'null'
                    for key in ['default_input_method', 'enabled_input_methods']:
                        assert shell('settings', 'get', 'secure', key).strip() == original[key], key
                    assert trace() == before_setup
                finally:
                    if original['selected_input_method_subtype'] == 'null':
                        shell('settings', 'delete', 'secure', 'selected_input_method_subtype')
                    else:
                        shell('settings', 'put', 'secure', 'selected_input_method_subtype', original['selected_input_method_subtype'])
                record_result('Repeated UI setup restores absent subtype after simulated partial backup settings')
            reset_screen()
            tab.capture_text.set(False)
            tab.record_button.invoke()
            wait_for(lambda: tab.state == 'recording' and not tab.pending)
            assert str(tab.save_button['state']) == 'normal'
            assert str(app.proxy_button['state']) == 'disabled'
            assert str(app.scrcpy_button['state']) == 'normal'
            if close_recording:
                app.close()
                wait_for(lambda: app.closed)
                assert not (library / 'session.json').exists()
                assert not (library / 'worker.lock').exists()
                record_result('Closing active recording discards safely and releases worker lock')
                return
            tab.stop_button.invoke()
            wait_for(lambda: tab.state == 'idle' and not tab.pending)
            assert str(app.proxy_button['state']) == 'normal'
            record_result('Record readiness, tool locking, Stop / Discard, and control restoration')

            tab.tree.selection_set(entries[0]['id'])
            root.update()
            with mock.patch('macro_tools.simpledialog.askstring', return_value='UI renamed'):
                tab.library_buttons['Rename'].invoke()
            wait_for(lambda: not tab.pending)
            assert tab.macros[entries[0]['id']]['name'] == 'UI renamed'
            exported = folder / 'ui-export.json'
            with mock.patch('macro_tools.filedialog.asksaveasfilename', return_value=str(exported)):
                tab.library_buttons['Export JSON'].invoke()
            wait_for(lambda: not tab.pending)
            assert exported.is_file()
            with mock.patch('macro_tools.filedialog.askopenfilename', return_value=str(exported)), mock.patch('macro_tools.simpledialog.askstring', return_value='UI imported'):
                tab.library_buttons['Import JSON'].invoke()
            wait_for(lambda: not tab.pending)
            imported = next(entry for entry in tab.macros.values() if entry['name'] == 'UI imported')
            tab.tree.selection_set(imported['id'])
            root.update()
            reset_screen()
            with mock.patch('macro_tools.RunMacroDialog') as dialog:
                dialog.return_value.result = {}
                tab.library_buttons['Run'].invoke()
            wait_for(lambda: tab.state == 'idle' and not tab.pending)
            assert trace()['clicks'] == 1
            tab.library_buttons['Delete'].invoke()
            wait_for(lambda: not tab.pending)
            assert imported['id'] not in tab.macros
            tab.library_buttons['Reload'].invoke()
            wait_for(lambda: not tab.pending)
            record_result('Library buttons rename / export / import / run / delete / reload on real phone')

            reset_screen()
            tab.tree.selection_set(entries[1]['id'])
            root.update()
            with mock.patch('macro_tools.RunMacroDialog') as dialog:
                dialog.return_value.result = {}
                tab.library_buttons['Run'].invoke()
            wait_for(lambda: tab.state == 'playing' and trace()['touches'])
            tab.stop_button.invoke()
            wait_for(lambda: tab.state == 'attention' and not tab.pending)
            assert trace()['touches'][-1]['action'] == 3
            tab.reset_button.invoke()
            wait_for(lambda: tab.state == 'idle' and not tab.pending)
            record_result('UI Stop cancels active held touch; Reset clears recovery and restores controls')

            reset_screen()
            with mock.patch('macro_tools.RunMacroDialog') as dialog:
                dialog.return_value.result = {}
                tab.library_buttons['Run'].invoke()
            wait_for(lambda: tab.state == 'playing' and trace()['touches'])
            app.close()
            wait_for(lambda: app.closed)
            assert trace()['touches'][-1]['action'] == 3
            assert not (library / 'session.json').exists()
            assert not (library / 'worker.lock').exists()
            record_result('Window close during real replay cancels input, cleans session, and exits worker')
        finally:
            if not app.closed:
                if tab.process and tab.ready:
                    tab.send('reset')
                    wait_for(lambda: not tab.pending)
                app.close()
                wait_for(lambda: app.closed)

    try:
        with mock.patch('macro_tools.DIRECTORY', folder), mock.patch('macro_tools.messagebox.showerror', side_effect=lambda title, message, **kwargs: errors.append(message)), mock.patch('macro_tools.messagebox.showinfo'), mock.patch('macro_tools.messagebox.askyesno', return_value=True), mock.patch('macro_tools.messagebox.askyesnocancel', return_value=False):
            run_window()
            run_window(close_recording=True)
        assert not errors, errors
        for key, value in original.items():
            assert shell('settings', 'get', 'secure', key).strip() == value, key
    finally:
        (folder / 'results.json').write_text(json.dumps({'serial': arguments.serial, 'results': results, 'errors': errors}, indent=2), encoding='utf-8')
        print('RESULTS ' + str(folder), flush=True)


if __name__ == '__main__':
    main()
