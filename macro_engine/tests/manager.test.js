import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import os from 'node:os';
import { fileURLToPath } from 'node:url';
import { mkdtemp, rm, readFile, writeFile, open } from 'node:fs/promises';
import { MacroManager } from '../manager.js';
import { MacroStore, MAX_BYTES, readJson, validName } from '../storage.js';
import { assertCompatible } from '../device.js';
import { context, recording } from './simulator/helpers.js';
import { KEYBOARD_ID } from '../simulator/text.js';

const previousKeyboard = 'normal.keyboard/.InputMethod';
const request = { serial: 'TEST_PHONE', adb: path.resolve('tools/scrcpy/adb.exe'), captureText: false };
const tick = () => new Promise(resolve => setImmediate(resolve));

async function temporary(testContext) {
  const root = await mkdtemp(path.join(os.tmpdir(), 'android-macro-test-'));
  testContext.after(async () => {
    assert.equal(path.dirname(root), path.resolve(os.tmpdir()));
    assert.ok(path.basename(root).startsWith('android-macro-test-'));
    await rm(root, { recursive: true, force: true });
  });
  return root;
}

function withText() {
  return { ...recording(), version: 2, textSteps: [
    { type: 'text', name: 'text1', text: 'Original text', startMs: 150, durationMs: 100 },
  ] };
}

async function fixture(testContext, options = {}) {
  const root = await temporary(testContext);
  const events = []; const calls = [];
  const settings = new Map([
    ['default_input_method', previousKeyboard], ['enabled_input_methods', previousKeyboard],
    ['selected_input_method_subtype', '7'],
  ]);
  const status = { installed: false, disconnected: false, cleanupFails: false, incomplete: false,
    failInstall: false, model: 'TEST MODEL', context: structuredClone(context), ...options };
  const makeAdb = ({ serial, marker }) => ({
    serial, marker,
    async select() { if (status.disconnected) throw new Error('Phone disconnected.'); },
    async probe() {
      calls.push('probe');
      if (status.probeWait) await status.probeWait;
      if (status.disconnected) throw new Error('Phone disconnected.');
      return { context: { ...structuredClone(status.context), serial }, model: status.model };
    },
    async checkReleased(device, signal) {
      calls.push('released'); signal.throwIfAborted();
      if (status.heldInput) throw new Error('Finger touching screen.');
    },
    async openReplay(device, signal) {
      calls.push('openReplay'); signal.throwIfAborted();
      this.replayBackend = status.backend ?? 'framework';
      return {
        ready: status.failReplay ? Promise.reject(new Error('Replay helper failed.')) : Promise.resolve(),
        async close() { calls.push('closeReplay'); },
      };
    },
    async cleanup() {
      calls.push('cleanup');
      if (status.cleanupFails || status.disconnected) throw new Error('Cannot clean up phone.');
    },
    async command(args) {
      calls.push(args);
      if (status.failInstall) throw new Error('Installation denied.');
      status.installed = true;
      return 'Success';
    },
    async shell(args) {
      calls.push(args);
      if (status.disconnected) throw new Error('Phone disconnected.');
      if (args[0] === 'settings' && args[1] === 'get') return settings.get(args[3]) ?? 'null';
      if (args[0] === 'settings' && args[1] === 'put') { settings.set(args[3], args[4]); return ''; }
      if (args[0] === 'settings' && args[1] === 'delete') { settings.delete(args[3]); return ''; }
      if (args[0] === 'ime') return `${previousKeyboard}\n${KEYBOARD_ID}\n`;
      if (['am', 'ps', 'pm'].includes(args[0])) return '';
      if (args[0] === 'content') {
        if (!status.installed) throw new Error('Keyboard missing.');
        return `Bundle[{result=${Buffer.from(JSON.stringify({ protocol: 1, ok: true,
          capturePasswords: true, timedReplay: true })).toString('base64')}}]`;
      }
      throw new Error('Unexpected fake ADB call.');
    },
  });
  const record = (adb, device, { signal, captureText, onReady }) => new Promise(resolve => {
    calls.push('record'); onReady();
    signal.addEventListener('abort', () => {
      const value = captureText ? withText() : recording(); value.device = device;
      if (status.incomplete) { value.complete = false; value.error = 'Finger still touching screen.'; }
      resolve(value);
    }, { once: true });
  });
  const replay = (adb, value, { signal, data }) => new Promise((resolve, reject) => {
    calls.push('replay'); status.replayed = value; status.data = data;
    status.finishReplay = resolve;
    signal.addEventListener('abort', () => reject(new Error('Stopped')), { once: true });
  });
  const manager = new MacroManager({ root, assets: fileURLToPath(new URL('../../tools/macros/', import.meta.url)), emit: event => events.push(event), makeAdb, record, replay });
  await manager.init();
  testContext.after(async () => { manager.interrupt(); await manager.session?.task; await manager.store.unlock(); });
  return { manager, root, events, calls, settings, status, makeAdb, record, replay };
}

test('setup reinstalls bundled keyboard, verifies both helpers and restores settings on every run', async testContext => {
  const { manager, calls, settings, events, status } = await fixture(testContext);
  const original = new Map(settings);
  for (const backend of ['framework', 'native']) {
    status.backend = backend;
    await manager.dispatch({ ...request, action: 'setup' });
    assert.equal(manager.state, 'idle');
    assert.equal(manager.session, null);
    assert.equal(await manager.store.metadata('session.json'), null);
    assert.deepEqual(settings, original);
    assert.deepEqual(manager.keyboards, {});
    assert.match(events.at(-1).message, /Macro setup complete.*TEST MODEL/);
    assert.match(events.at(-1).message, backend === 'native' ? /native raw input/ : /Android framework/);
  }
  assert.equal(calls.filter(value => value === 'released').length, 2);
  assert.equal(calls.filter(value => value === 'openReplay').length, 2);
  assert.equal(calls.filter(value => value === 'closeReplay').length, 2);
  const installs = calls.filter(value => Array.isArray(value) && value.includes('install'));
  assert.equal(installs.length, 2);
  assert.ok(installs.every(value => value.includes('--no-incremental') && value.includes('-r')));
  assert.ok(calls.some(value => Array.isArray(value) && value.join(' ') === 'pm enable --user current local.androidtools.recorder'));
  assert.ok(!calls.includes('record') && !calls.includes('replay'));
  assert.deepEqual((await manager.store.list()).macros, []);
});

test('setup restores absent keyboard subtype after backup without leaving a new setting', async testContext => {
  const { manager, settings } = await fixture(testContext);
  settings.delete('selected_input_method_subtype');
  const original = new Map(settings);
  await manager.setup(request);
  assert.deepEqual(settings, original);
  assert.equal(manager.state, 'idle');
});

test('setup refuses held input and closes failed replay helper without selecting keyboard', async testContext => {
  const { manager, calls, settings, status } = await fixture(testContext, { heldInput: true });
  const original = new Map(settings);
  await assert.rejects(manager.setup(request), /Finger touching screen/);
  assert.equal(manager.state, 'idle');
  assert.ok(!calls.includes('openReplay'));
  status.heldInput = false; status.failReplay = true;
  await assert.rejects(manager.setup(request), /Replay helper failed/);
  assert.ok(calls.includes('closeReplay'));
  assert.ok(!calls.some(value => Array.isArray(value) && value.includes('install')));
  assert.deepEqual(settings, original);
  assert.equal(await manager.store.metadata('session.json'), null);
});

test('setup installation failure restores settings; failed cleanup retains recoverable marker', async testContext => {
  const { manager, settings, status } = await fixture(testContext, { failInstall: true });
  const original = new Map(settings);
  await assert.rejects(manager.setup(request), /Installation denied/);
  assert.equal(manager.state, 'idle');
  assert.deepEqual(settings, original);
  assert.equal(await manager.store.metadata('session.json'), null);
  status.cleanupFails = true;
  await assert.rejects(manager.setup(request), /Installation denied/);
  assert.equal(manager.state, 'attention');
  assert.ok(await manager.store.metadata('session.json'));
  status.cleanupFails = false;
  await manager.stop(true);
  assert.equal(manager.state, 'idle');
});

test('setup cancellation before deployment leaves no helpers, keyboard changes or recovery marker', async testContext => {
  let release;
  const probeWait = new Promise(resolve => { release = resolve; });
  const { manager, calls, settings } = await fixture(testContext, { probeWait });
  const original = new Map(settings);
  const settingUp = manager.setup(request);
  while (!calls.includes('probe')) await tick();
  manager.interrupt(); release();
  await assert.rejects(settingUp, /stop requested/);
  assert.equal(manager.state, 'idle');
  assert.ok(!calls.includes('openReplay'));
  assert.deepEqual(settings, original);
  assert.equal(await manager.store.metadata('session.json'), null);
});

test('setup failure after keyboard selection restores enabled methods and subtype', async testContext => {
  const { manager, settings } = await fixture(testContext);
  const original = new Map(settings);
  const setupKeyboard = manager.setupKeyboard.bind(manager);
  manager.setupKeyboard = async (...args) => {
    await setupKeyboard(...args);
    throw new Error('Verification interrupted.');
  };
  await assert.rejects(manager.setup(request), /Verification interrupted/);
  assert.equal(manager.state, 'idle');
  assert.deepEqual(settings, original);
  assert.deepEqual(manager.keyboards, {});
});

test('library saves, renames, exports source JSON, reloads and deletes', async testContext => {
  const root = await temporary(testContext);
  const store = new MacroStore(path.join(root, 'library')); await store.init();
  const original = withText();
  const macro = await store.save(original, ' Test ', 'MODEL');
  assert.equal(macro.name, 'Test'); assert.equal(macro.durationMs, 250); assert.equal(macro.requiresKeyboard, true);
  await store.rename(macro.id, 'Renamed');
  const destination = path.join(root, 'export.json'); await store.export(macro.id, destination);
  assert.deepEqual(await readJson(destination), original);
  assert.equal((await store.list()).macros[0].name, 'Renamed');
  await store.remove(macro.id); assert.deepEqual((await store.list()).macros, []);
});

test('library rejects invalid names, path traversal, oversized and corrupt JSON without modifying files', async testContext => {
  const root = await temporary(testContext); const store = new MacroStore(root); await store.init();
  for (const name of ['', ' ', 'x'.repeat(65), 'line\nbreak', null]) assert.throws(() => validName(name));
  await assert.rejects(store.get('../session'), /Invalid macro ID/);
  const macro = await store.save(recording(), 'Good', 'MODEL');
  await assert.rejects(store.export(macro.id, path.join(root, 'session.json')), /outside macro library/);
  await writeFile(store.filename(macro.id), '{broken');
  assert.equal((await store.list()).errors.length, 1);
  assert.equal(await readFile(store.filename(macro.id), 'utf8'), '{broken');
  const large = path.join(root, 'large.json'); const file = await open(large, 'w');
  await file.truncate(MAX_BYTES + 1); await file.close();
  await assert.rejects(readJson(large), /16 MB/);
});

test('worker lock prevents concurrent owners and permits orderly reopening', async testContext => {
  const root = await temporary(testContext); const first = new MacroStore(root); const second = new MacroStore(root);
  await first.init(); await first.lock();
  try { await assert.rejects(second.lock(), /Another macro worker/); }
  finally { await first.unlock(); }
  await second.lock(); await second.unlock();
});

test('same-model phones rebind only matching screen, orientation, touch identity and ranges', () => {
  const value = recording(); const other = { ...structuredClone(context), serial: 'OTHER_PHONE' };
  assert.doesNotThrow(() => assertCompatible(value, other, 'MODEL', 'MODEL'));
  assert.throws(() => assertCompatible(value, other, 'OTHER_MODEL', 'MODEL'), /model/);
  for (const field of ['width', 'height', 'rotation']) {
    assert.throws(() => assertCompatible(value, { ...other, [field]: other[field] + 1 }, 'MODEL', 'MODEL'));
  }
  const different = structuredClone(other); different.touch.x.max++;
  assert.throws(() => assertCompatible(value, different, 'MODEL', 'MODEL'), /range/);
  different.touch.name = 'Other touchscreen';
  assert.throws(() => assertCompatible(value, different, 'MODEL', 'MODEL'), /identity/);
});

test('touch capture saves only after ready and blocks conflicting library operations', async testContext => {
  const { manager } = await fixture(testContext);
  await manager.begin(request); assert.equal(manager.state, 'recording');
  await assert.rejects(manager.dispatch({ action: 'rename', macroId: 'unused', name: 'Name' }), /reset recorder/);
  await manager.save('Touch'); assert.equal(manager.state, 'idle');
  assert.equal((await manager.store.list()).macros.length, 1);
  assert.equal(await manager.store.metadata('session.json'), null);
});

test('editable capture preserves text and restores previous keyboard and subtype', async testContext => {
  const { manager, settings } = await fixture(testContext);
  await manager.begin({ ...request, captureText: true });
  assert.equal(settings.get('default_input_method'), KEYBOARD_ID);
  await manager.save('Editable');
  assert.equal(settings.get('default_input_method'), previousKeyboard);
  assert.equal(settings.get('selected_input_method_subtype'), '7');
  assert.equal(settings.get('enabled_input_methods'), previousKeyboard);
  const entry = (await manager.store.list()).macros[0];
  assert.equal(entry.textInputs[0].value, 'Original text');
});

test('replay text overrides and compatible serial binding never mutate saved defaults', async testContext => {
  const { manager, status } = await fixture(testContext);
  const entry = await manager.store.save(withText(), 'Text', 'TEST MODEL');
  const before = await readFile(manager.store.filename(entry.id), 'utf8');
  await manager.play({ ...request, serial: 'OTHER_PHONE', macroId: entry.id, data: { text1: '' } });
  assert.equal(status.replayed.device.serial, 'OTHER_PHONE'); assert.equal(status.data.text1, '');
  status.finishReplay(); await manager.session.task;
  assert.equal(manager.state, 'idle'); assert.equal(await readFile(manager.store.filename(entry.id), 'utf8'), before);
});

test('unknown text inputs reject before phone access', async testContext => {
  const { manager, calls } = await fixture(testContext);
  const entry = await manager.store.save(withText(), 'Text', 'TEST MODEL');
  await assert.rejects(manager.play({ ...request, macroId: entry.id, data: { wrong: 'secret' } }), /Unknown text variable/);
  assert.deepEqual(calls, []); assert.equal(manager.state, 'idle');
});

test('stopped replay retains recovery marker until explicit reset', async testContext => {
  const { manager } = await fixture(testContext); const entry = await manager.store.save(recording(), 'Touch', 'TEST MODEL');
  await manager.play({ ...request, macroId: entry.id }); await manager.stop();
  assert.equal(manager.state, 'attention'); assert.ok(await manager.store.metadata('session.json'));
  await manager.stop(true); assert.equal(manager.state, 'idle');
  assert.equal(await manager.store.metadata('session.json'), null);
});

test('disconnect cleanup failure survives worker restart and resets on original serial', async testContext => {
  const { manager, root, status, makeAdb, record, replay } = await fixture(testContext);
  await manager.begin(request); status.disconnected = true;
  await assert.rejects(manager.stop(true), /clean up/); assert.equal(manager.state, 'attention');
  await manager.store.unlock();
  const recovered = new MacroManager({ root, assets: '.', makeAdb, record, replay });
  await recovered.init(); testContext.after(() => recovered.store.unlock());
  assert.equal(recovered.state, 'attention'); status.disconnected = false;
  await recovered.stop(true); assert.equal(recovered.state, 'idle');
});

test('failed keyboard installation can reset without requiring unavailable helper bridge', async testContext => {
  const { manager, settings } = await fixture(testContext, { failInstall: true });
  await assert.rejects(manager.begin({ ...request, captureText: true }), /Installation denied/);
  assert.equal(manager.state, 'attention'); await manager.stop(true);
  assert.equal(manager.state, 'idle'); assert.equal(settings.get('default_input_method'), previousKeyboard);
});

test('keyboard signing conflict preserves package data and gives actionable diagnostic', async testContext => {
  const { manager } = await fixture(testContext, { failInstall: true });
  const original = manager.makeAdb;
  manager.makeAdb = options => {
    const adb = original(options);
    adb.command = async () => { throw new Error('ADB command failed: INSTALL_FAILED_UPDATE_INCOMPATIBLE'); };
    return adb;
  };
  await assert.rejects(manager.deviceCommand(request, 'repair_keyboard'), /signing conflict.*No app was uninstalled/);
  await manager.stop(true);
  assert.equal(manager.state, 'idle');
});

test('stop during startup prevents capture and incomplete captures are never saved', async testContext => {
  let release;
  const probeWait = new Promise(resolve => { release = resolve; });
  const { manager, calls, status } = await fixture(testContext, { probeWait });
  const starting = manager.begin(request);
  while (!calls.includes('probe')) await tick();
  manager.interrupt(); release(); await assert.rejects(starting, /stop requested/);
  assert.ok(!calls.includes('record')); await manager.stop(true);
  status.probeWait = null; status.incomplete = true;
  await manager.begin(request); await assert.rejects(manager.save('Incomplete'), /Recording incomplete/);
  assert.deepEqual((await manager.store.list()).macros, []); await manager.stop(true);
});

test('manual keyboard change is never overwritten during capture cleanup', async testContext => {
  const { manager, settings } = await fixture(testContext);
  await manager.begin({ ...request, captureText: true });
  settings.set('default_input_method', 'manual.keyboard/.Input');
  await manager.save('Manual'); assert.equal(settings.get('default_input_method'), 'manual.keyboard/.Input');
});

test('reset restores enabled methods and subtype when Android changes IME during force-stop', async testContext => {
  const { manager, settings } = await fixture(testContext);
  const enabled = settings.get('enabled_input_methods');
  const subtype = settings.get('selected_input_method_subtype');
  await manager.begin({ ...request, captureText: true });
  const original = manager.session.adb.shell;
  manager.session.adb.shell = async args => {
    if (args[0] === 'am' && args[1] === 'force-stop') settings.set('default_input_method', previousKeyboard);
    return original(args);
  };
  await manager.stop(true);
  assert.equal(settings.get('default_input_method'), previousKeyboard);
  assert.equal(settings.get('enabled_input_methods'), enabled);
  assert.equal(settings.get('selected_input_method_subtype'), subtype);
  assert.deepEqual(manager.keyboards, {});
});

test('reset still preserves a keyboard manually selected before force-stop', async testContext => {
  const { manager, settings } = await fixture(testContext);
  await manager.begin({ ...request, captureText: true });
  settings.set('default_input_method', 'manual.keyboard/.Input');
  await manager.stop(true);
  assert.equal(settings.get('default_input_method'), 'manual.keyboard/.Input');
});

test('reset verifies keyboard process shutdown before clearing recovery metadata', async testContext => {
  const { manager, calls, settings } = await fixture(testContext);
  await manager.begin({ ...request, captureText: true });
  const original = manager.session.adb.shell;
  manager.session.adb.shell = async args => args[0] === 'ps' ? 'u0_a123 123 1 local.androidtools.recorder' : original(args);
  await assert.rejects(manager.stop(true), /still running/);
  assert.equal(manager.state, 'attention'); assert.ok(await manager.store.metadata('session.json'));
  manager.session.adb.shell = original;
  await manager.stop(true);
  assert.equal(settings.get('default_input_method'), previousKeyboard);
  assert.ok(calls.some(value => Array.isArray(value) && value[0] === 'am' && value[1] === 'force-stop'));
  assert.equal(await manager.store.metadata('session.json'), null);
});

test('import preserves source JSON and rejects incompatible touchscreen', async testContext => {
  const { manager, root, status } = await fixture(testContext);
  const value = recording(); const filename = path.join(root, 'import.json');
  await writeFile(filename, JSON.stringify(value));
  await manager.import({ ...request, filename, name: 'Imported' });
  assert.deepEqual((await manager.store.get((await manager.store.list()).macros[0].id)).recording, value);
  status.context.touch.name = 'Incompatible';
  await assert.rejects(manager.import({ ...request, filename, name: 'Rejected' }), /identity/);
  assert.equal((await manager.store.list()).macros.length, 1); await manager.stop(true);
});
