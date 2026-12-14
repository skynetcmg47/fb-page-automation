import path from 'node:path';
import { access } from 'node:fs/promises';
import { setTimeout as delay } from 'node:timers/promises';
import { MacroStore, readJson, validName } from './storage.js';
import { PhoneAdb, assertCompatible } from './device.js';
import { validateRecording } from './simulator/events.js';
import { recordTouches } from './simulator/recorder.js';
import { replayTouches } from './simulator/player.js';
import { KEYBOARD_ID, keyboardCommand as bridgeCommand, requireKeyboard as bridgeReady, resolveTextValues } from './simulator/text.js';

const ownKeyboard = value => [KEYBOARD_ID, 'local.androidtools.recorder/local.androidtools.recorder.RecorderKeyboard'].includes(value);
const validKeyboard = value => typeof value === 'string' && /^[\w.]+\/[\w.]+$/.test(value);
const keyboardCommand = async (...args) => {
  try { return await bridgeCommand(...args); }
  catch { throw new Error('Recorder keyboard command failed. Check phone keyboard, then Reset Recorder or Repair Keyboard.'); }
};

export class MacroManager {
  constructor({ root, assets, emit = () => {}, makeAdb = options => new PhoneAdb(options), record = recordTouches, replay = replayTouches }) {
    this.store = new MacroStore(root); this.assets = assets; this.emit = emit;
    this.makeAdb = makeAdb; this.record = record; this.replay = replay;
    this.state = 'idle'; this.session = null; this.marker = null; this.keyboards = {};
  }
  async init() {
    await this.store.init(); await this.store.lock();
    try {
      this.keyboards = await this.store.metadata('keyboards.json', {});
      this.marker = await this.store.metadata('session.json');
      this.change(this.marker ? 'attention' : 'idle', this.marker
        ? 'Interrupted macro session found. Reconnect original phone, inspect screen, then Reset Recorder.' : 'Macro library ready.');
    } catch (error) { await this.store.unlock(); throw error; }
  }
  change(state, message) {
    this.state = state;
    this.emit({ type: 'state', state, message, serial: this.marker?.serial ?? null });
  }
  idle() {
    if (this.state !== 'idle' || this.session) throw new Error('Stop or reset recorder before another operation.');
  }
  async library() {
    const listing = await this.store.list();
    this.emit({ type: 'library', ...listing }); return listing;
  }
  persist() { return this.store.setMetadata('session.json', this.marker); }
  adbFor(marker) {
    if (!marker || typeof marker.adb !== 'string' || !path.isAbsolute(marker.adb) ||
        typeof marker.serial !== 'string' || !marker.serial || !Array.isArray(marker.helpers)) {
      throw new Error('Invalid recovery metadata. Keep session.json and inspect before continuing.');
    }
    return this.makeAdb({ executable: marker.adb, serial: marker.serial, assets: this.assets, marker,
      persist: () => this.persist() });
  }
  async start(request, kind) {
    this.idle();
    if (typeof request.serial !== 'string' || !request.serial || !path.isAbsolute(request.adb ?? '')) {
      throw new Error('Select an authorized device and valid ADB executable first.');
    }
    this.marker = { serial: request.serial, adb: request.adb, kind, helpers: [], keyboardTouched: false };
    const session = { kind, controller: new AbortController(), finishing: false, task: null };
    this.session = session;
    this.change('starting', 'Checking phone and preparing macro session...');
    await this.persist();
    session.adb = this.adbFor(this.marker);
    return session;
  }
  interrupt() { this.session?.controller.abort(new Error('Macro stop requested.')); }
  async setupKeyboard(adb, reinstall = false) {
    const serial = adb.serial;
    const current = (await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim();
    if (!ownKeyboard(current)) {
      if (!validKeyboard(current)) throw new Error('Previous keyboard unknown. Select keyboard in Android Settings before recording.');
      this.keyboards[serial] = {
        previous: current,
        enabled: (await adb.shell(['settings', 'get', 'secure', 'enabled_input_methods'])).trim(),
        subtype: (await adb.shell(['settings', 'get', 'secure', 'selected_input_method_subtype'])).trim(),
      };
      await this.store.setMetadata('keyboards.json', this.keyboards);
    } else if (!this.keyboards[serial]) {
      throw new Error('Previous keyboard unknown. Choose normal keyboard in Android Settings, then retry.');
    }
    this.marker.keyboardTouched = true; await this.persist();
    const available = !reinstall && await keyboardCommand(adb, 'status').then(
      status => status.capturePasswords === true && status.timedReplay === true, () => false);
    if (!available) {
      const apk = path.join(this.assets, 'recorder-keyboard.apk');
      await access(apk).catch(() => { throw new Error('Recorder keyboard APK missing. Restore tools/macros/recorder-keyboard.apk.'); });
      let output;
      try { output = await adb.command(['-s', serial, 'install', '--no-incremental', '-r', apk], { timeout: 60000 }); }
      catch (error) {
        if (/INSTALL_FAILED_UPDATE_INCOMPATIBLE/.test(error.message)) {
          throw new Error('Android Tools Recorder Keyboard signing conflict. Keep existing app data; use an APK signed with its original key. No app was uninstalled.');
        }
        throw error;
      }
      if (!/\bSuccess\b/.test(output)) throw new Error('Recorder keyboard installation failed. Check phone.');
      await adb.shell(['pm', 'enable', '--user', 'current', 'local.androidtools.recorder']);
    }
    const deadline = Date.now() + 10000;
    let keyboard;
    do {
      const methods = await adb.shell(['ime', 'list', '-a', '-s'], { timeout: 3000 });
      keyboard = methods.split(/\r?\n/).map(method => method.trim()).find(ownKeyboard);
      if (keyboard) break;
      if (Date.now() >= deadline) throw new Error('Android did not register recorder keyboard. Reconnect phone and retry.');
      await delay(250);
    } while (!keyboard);
    const enabled = (await adb.shell(['settings', 'get', 'secure', 'enabled_input_methods'])).trim();
    const entries = enabled && enabled !== 'null' ? enabled.split(':') : [];
    if (!entries.some(entry => ownKeyboard(entry.split(';')[0]))) {
      await adb.shell(['settings', 'put', 'secure', 'enabled_input_methods', [...entries, keyboard].join(':')]);
    }
    await adb.shell(['settings', 'put', 'secure', 'selected_input_method_subtype', '-1']);
    await adb.shell(['settings', 'put', 'secure', 'default_input_method', keyboard]);
    let status;
    try { status = await bridgeReady(adb); }
    catch { throw new Error('Recorder keyboard not ready. Inspect keyboard selection, then Reset Recorder.'); }
    if (!status.capturePasswords || !status.timedReplay) throw new Error('Recorder keyboard protocol outdated. Use Repair Keyboard.');
  }
  async restoreKeyboard(adb, explicit = false, clear = true, selectedBeforeStop = false) {
    const previous = this.keyboards[adb.serial];
    if (!previous || !validKeyboard(previous.previous)) {
      if (explicit) throw new Error('Previous keyboard unknown. Restore through Android Settings.');
      return;
    }
    const current = (await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim();
    if (!ownKeyboard(current) && !selectedBeforeStop) {
      if (explicit) throw new Error('Keyboard changed manually; your selection was kept.');
      return;
    }
    if (clear) await keyboardCommand(adb, 'clear');
    await adb.shell(['settings', 'put', 'secure', 'default_input_method', previous.previous]);
    if ((await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim() !== previous.previous) {
      throw new Error('Previous keyboard could not be restored. Use Android keyboard settings.');
    }
    if (/^-?\d+$/.test(previous.subtype)) {
      await adb.shell(['settings', 'put', 'secure', 'selected_input_method_subtype', previous.subtype]);
    } else if (previous.subtype === 'null') {
      await adb.shell(['settings', 'delete', 'secure', 'selected_input_method_subtype']);
    }
    const enabled = (await adb.shell(['settings', 'get', 'secure', 'enabled_input_methods'])).trim().split(':');
    const wasEnabled = previous.enabled?.split(':').some(entry => ownKeyboard(entry.split(';')[0]));
    if (!wasEnabled) await adb.shell(['settings', 'put', 'secure', 'enabled_input_methods',
      enabled.filter(entry => !ownKeyboard(entry.split(';')[0])).join(':')]);
    delete this.keyboards[adb.serial];
    await this.store.setMetadata('keyboards.json', this.keyboards);
  }
  async cleanup(recover = false) {
    if (!this.marker) return;
    const adb = this.session?.adb ?? this.adbFor(this.marker);
    await adb.cleanup();
    if (this.marker.keyboardTouched) {
      if (recover) {
        const selectedBeforeStop = ownKeyboard((await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim());
        await adb.shell(['am', 'force-stop', '--user', 'current', 'local.androidtools.recorder']);
        const processes = await adb.shell(['ps', '-A']);
        if (/(?:^|\s)local\.androidtools\.recorder(?::\S*)?(?:\s|$)/m.test(processes)) {
          throw new Error('Recorder keyboard process is still running; recovery refused.');
        }
        await this.restoreKeyboard(adb, false, false, selectedBeforeStop);
      } else {
        if (this.marker.playbackToken) {
          await keyboardCommand(adb, 'cancel-playback', { token: this.marker.playbackToken });
          const playback = await keyboardCommand(adb, 'playback-status', { token: this.marker.playbackToken });
          if (!['cancelled', 'complete', 'failed'].includes(playback.state)) throw new Error('Keyboard playback did not stop. Reset Recorder.');
        }
        try { await keyboardCommand(adb, 'clear'); }
        catch (error) {
          const current = (await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim();
          if (this.marker.textSession || ownKeyboard(current)) throw error;
        }
        await this.restoreKeyboard(adb);
      }
    }
    await this.store.clearMetadata('session.json');
    this.session = null; this.marker = null;
  }
  async begin(request) {
    const session = await this.start(request, 'recording');
    try {
      const { context, model } = await session.adb.probe(); session.model = model;
      session.controller.signal.throwIfAborted();
      if (request.captureText !== false) await this.setupKeyboard(session.adb);
      session.controller.signal.throwIfAborted();
      this.marker.textSession = request.captureText !== false; await this.persist();
      let ready;
      const started = new Promise(resolve => { ready = resolve; });
      session.task = this.record(session.adb, context, {
        signal: session.controller.signal, captureText: request.captureText !== false,
        onReady: ready, log: message => this.emit({ type: 'log', message }),
      }).then(recording => {
        if (!session.finishing) this.change('attention', 'Capture ended unexpectedly. Stop or Reset Recorder before continuing.');
        return recording;
      }).catch(() => {
        session.failed = true;
        if (!session.finishing) this.change('attention', 'Capture failed. Inspect phone, then Reset Recorder.');
      });
      await Promise.race([started, session.task.then(() => {
        throw new Error('Touch capture failed to initialize. Check input permissions and keep fingers and held keys off screen.');
      })]);
      session.controller.signal.throwIfAborted();
      this.change('recording', 'Recording ready. Perform actions on phone; keep one finger on screen at most.');
    } catch (error) {
      this.change('attention', 'Recorder setup failed. Stop or Reset Recorder before continuing.'); throw error;
    }
  }
  async save(name) {
    name = validName(name);
    const session = this.session;
    if (this.state !== 'recording' || session?.kind !== 'recording') throw new Error('No active recording to save.');
    session.finishing = true; this.change('saving', 'Stopping capture and saving macro...'); this.interrupt();
    try {
      const recording = await session.task;
      if (session.failed || !recording?.complete) throw new Error('Recording incomplete; nothing saved. Lift fingers, keep display fixed, and check keyboard before Reset Recorder.');
      const entry = await this.store.save(recording, name, session.model);
      await this.cleanup(); this.change('idle', 'Macro saved. Previous keyboard restored.');
      await this.library(); return entry;
    } catch (error) { this.change('attention', 'Save or cleanup failed. Reset Recorder; library files are kept.'); throw error; }
  }
  async play(request) {
    this.idle();
    const entry = await this.store.get(request.macroId);
    resolveTextValues(entry.recording, request.data);
    const session = await this.start(request, 'playing');
    try {
      const { context, model } = await session.adb.probe();
      assertCompatible(entry.recording, context, model, entry.model);
      session.controller.signal.throwIfAborted();
      if (entry.recording.textSteps?.length) await this.setupKeyboard(session.adb);
      session.controller.signal.throwIfAborted();
      this.marker.textSession = Boolean(entry.recording.textSteps?.length); await this.persist();
      const recording = { ...entry.recording, device: context };
      this.change('playing', 'Replaying macro. Already-sent actions may finish after Stop.');
      session.task = this.replay(session.adb, recording, { signal: session.controller.signal, data: request.data,
        log: message => this.emit({ type: 'log', message }) }).then(async () => {
        if (!session.finishing) {
          await this.cleanup(); this.change('idle', 'Replay finished. Previous keyboard restored.');
        }
      }).catch(() => {
        if (!session.finishing) this.change('attention', 'Replay failed or phone disconnected. Inspect phone, then Reset Recorder.');
      });
    } catch (error) { this.change('attention', 'Replay setup failed. Reset Recorder before continuing.'); throw error; }
  }
  async stop(reset = false) {
    if (!this.session && !this.marker) { this.change('idle', 'Recorder idle.'); return; }
    const wasPlaying = this.session?.kind === 'playing' || this.marker?.kind === 'playing';
    if (this.session) this.session.finishing = true;
    this.change('stopping', 'Stopping macro and checking owned helpers...'); this.interrupt();
    try {
      await this.session?.task;
      if (wasPlaying && !reset) {
        this.change('attention', 'Replay stopped. Inspect phone for completed actions, then Reset Recorder.'); return;
      }
      await this.cleanup(reset); this.change('idle', 'Recorder reset. Previous keyboard restored when still selected.');
    } catch (error) { this.change('attention', 'Cleanup failed. Reconnect original phone and retry Reset Recorder.'); throw error; }
  }
  async deviceCommand(request, action) {
    const session = await this.start(request, 'keyboard');
    try {
      await session.adb.select(request.serial);
      if (action === 'repair_keyboard') await this.setupKeyboard(session.adb, true);
      else await this.restoreKeyboard(session.adb, true);
      session.controller.signal.throwIfAborted();
      await this.cleanup(); this.change('idle', 'Keyboard operation finished. Previous keyboard restored.');
    } catch (error) { this.change('attention', 'Keyboard operation failed. Inspect keyboard, then Reset Recorder.'); throw error; }
  }
  async setup(request) {
    const session = await this.start(request, 'setup');
    const signal = session.controller.signal;
    try {
      const { context, model } = await session.adb.probe();
      signal.throwIfAborted();
      this.change('starting', 'Macro setup: checking recorder and replay helpers. Keep phone unlocked; release all touches and keys.');
      await session.adb.checkReleased(context, signal);
      const replay = await session.adb.openReplay(context, signal);
      try { await replay.ready; }
      finally { await replay.close(); }
      signal.throwIfAborted();
      this.change('starting', 'Macro setup: installing and verifying bundled recorder keyboard...');
      await this.setupKeyboard(session.adb, true);
      signal.throwIfAborted();
      const backend = session.adb.replayBackend === 'native' ? 'native raw input' : 'Android framework (no root)';
      await this.cleanup();
      this.change('idle', `Macro setup complete: ${model}, ${context.width}x${context.height}. ` +
        `Recorder ready; replay helper ready via ${backend}; editable-text keyboard verified. ` +
        'Previous keyboard restored. Helpers redeploy automatically for each session.');
    } catch (error) {
      try {
        await this.cleanup(true);
        this.change('idle', 'Macro setup failed. Temporary helpers removed; previous keyboard restored when still selected. Retry Setup Macro Feature.');
      } catch {
        this.change('attention', 'Macro setup cleanup incomplete. Reconnect original phone, then Reset Recorder.');
      }
      throw error;
    }
  }
  async import(request) {
    this.idle(); validName(request.name);
    const recording = validateRecording(await readJson(request.filename));
    const session = await this.start(request, 'import');
    try {
      const { context, model } = await session.adb.probe();
      assertCompatible(recording, context, model);
      session.controller.signal.throwIfAborted();
      const entry = await this.store.save(recording, request.name, model);
      await this.cleanup(); this.change('idle', 'Recording imported.'); await this.library(); return entry;
    } catch (error) { this.change('attention', 'Import failed. Reset Recorder before continuing.'); throw error; }
  }
  async dispatch(request) {
    switch (request.action) {
      case 'list': return this.library();
      case 'begin': return this.begin(request);
      case 'save': return this.save(request.name);
      case 'play': return this.play(request);
      case 'stop': return this.stop();
      case 'reset': return this.stop(true);
      case 'setup': return this.setup(request);
      case 'repair_keyboard': case 'restore_keyboard': return this.deviceCommand(request, request.action);
      case 'import': return this.import(request);
      case 'rename': this.idle(); await this.store.rename(request.macroId, request.name); return this.library();
      case 'delete': this.idle(); await this.store.remove(request.macroId); return this.library();
      case 'export': this.idle(); return this.store.export(request.macroId, request.filename);
      case 'shutdown': await this.stop(true); await this.store.unlock(); return;
      default: throw new Error('Unknown macro command.');
    }
  }
}
