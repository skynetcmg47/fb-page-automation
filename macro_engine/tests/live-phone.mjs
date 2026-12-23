import assert from 'node:assert/strict';
import path from 'node:path';
import os from 'node:os';
import { mkdtemp, readFile, writeFile, access } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';
import { setTimeout as delay } from 'node:timers/promises';
import { MacroManager } from '../manager.js';
import { replayTouches } from '../simulator/player.js';
import { PhoneAdb } from '../device.js';
import { parseTouchDevices } from '../simulator/adb.js';
import { gestureFrames } from '../simulator/raw.js';
import { keyboardCommand, KEYBOARD_ID } from '../simulator/text.js';

const directory = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
const serial = process.argv[process.argv.indexOf('--serial') + 1];
if (!process.argv.includes('--serial') || !serial || serial.startsWith('--')) throw new Error('Explicit --serial PHONE required. This test installs dedicated helpers and sends input only to its offline verifier.');
const folder = await mkdtemp(path.join(os.tmpdir(), 'android-macro-acceptance-'));
const assets = path.join(directory, 'tools/macros');
const adbIndex = process.argv.indexOf('--adb');
const request = { adb: path.resolve(adbIndex >= 0 ? process.argv[adbIndex + 1] : process.env.ADB || path.join(directory, 'tools/scrcpy/adb.exe')), serial };
const application = 'local.androidtools.macroverify';
let fixturePath;
const events = [];
const manager = new MacroManager({ root: path.join(folder, 'library'), assets,
  emit: event => events.push(event),
  replay: async (...args) => {
    try { return await replayTouches(...args); }
    catch (error) {
      events.push({ type: 'test-replay-error', message: error.message });
      throw error;
    }
  },
  makeAdb: options => {
    const adb = new PhoneAdb(options);
    const context = adb.context.bind(adb);
    adb.context = selected => context(selected || fixturePath);
    return adb;
  },
});
const adb = new PhoneAdb({ executable: request.adb, serial, assets, marker: { helpers: [] }, persist: async () => {} });
const results = [];
const original = {};
let driver;
let driverRemote;
let driverClosed;
let driverOutput = '';

async function waitFor(predicate, timeout = 30000) {
  const end = Date.now() + timeout;
  while (Date.now() < end) {
    const result = await predicate();
    if (result) return result;
    await delay(50);
  }
  throw new Error('Timed out waiting for live phone condition');
}

async function test(name, action) {
  const filterIndex = process.argv.indexOf('--filter');
  if (filterIndex >= 0 && !new RegExp(process.argv[filterIndex + 1]).test(name)) return;
  const started = Date.now();
  try {
    await action();
    results.push({ name, status: 'PASS', durationMs: Date.now() - started });
    console.log(`PASS ${name}`);
  } catch (error) {
    await trace().then(value => writeFile(path.join(folder, `failure-${results.length + 1}.json`), JSON.stringify(value, null, 2))).catch(() => {});
    results.push({ name, status: 'FAIL', error: error.message, durationMs: Date.now() - started });
    console.log(`FAIL ${name}: ${error.message}`);
    await manager.stop(true).catch(() => {});
  }
  await writeFile(path.join(folder, 'results.json'), JSON.stringify({ serial, folder, original, results, events }, null, 2));
}

async function trace() {
  return JSON.parse(await adb.shell(['run-as', application, 'cat', 'files/trace.json']));
}

async function resetScreen() {
  await adb.shell(['am', 'force-stop', application]);
  await adb.shell(['am', 'start', '-W', '-n', `${application}/.VerifyActivity`]);
  await waitFor(async () => {
    const value = await trace().catch(() => null);
    if (!value || value.clicks !== 0 || value.touches.length !== 0 || value.text !== '') return false;
    if ((await adb.display()).rotation !== 0) return false;
    const windows = await adb.shell(['dumpsys', 'window']);
    return windows.split(/\r?\n/).some(line => line.includes('mCurrentFocus=') && line.includes(application));
  });
  await delay(350);
}

function gesture(x, y, startMs = 0, durationMs = 70, destination) {
  const end = destination || { x, y };
  const points = destination ? Array.from({ length: 6 }, (_, index) => ({
    x: Math.round(x + (end.x - x) * index / 5), y: Math.round(y + (end.y - y) * index / 5), atMs: Math.round(durationMs * index / 5),
  })) : [{ x, y, atMs: 0 }, { ...end, atMs: durationMs }];
  return { startMs, durationMs, points };
}

async function saveFixture(name, gestures, textSteps, raw = false) {
  const { context, model } = await manager.adbFor({ ...request, helpers: [] }).probe();
  const recording = { version: raw ? 3 : textSteps ? 2 : 1, complete: true, recordedAt: new Date().toISOString(), device: context, gestures };
  if (textSteps) recording.textSteps = textSteps;
  if (raw) {
    recording.frames = gestures.flatMap(value => gestureFrames(value, context));
    recording.initialState = { version: 1, slot: 0, slots: [{ x: context.touch.x.min, y: context.touch.y.min }] };
    recording.textSteps ||= [];
  }
  return manager.store.save(recording, name, model);
}

async function play(entry, data = {}) {
  await manager.play({ ...request, macroId: entry.id, data });
  await manager.session?.task;
  assert.equal(manager.state, 'idle', events.findLast(event => event.type === 'test-replay-error')?.message ?? events.at(-1)?.message);
  await delay(200);
  return trace();
}

async function keyboardRestored() {
  for (const key of Object.keys(original)) assert.equal((await adb.shell(['settings', 'get', 'secure', key])).trim(), original[key], key);
}

async function startDriver() {
  const abi = (await adb.shell(['getprop', 'ro.product.cpu.abi'])).trim();
  driverRemote = `/data/local/tmp/android-tools-test-${randomUUID()}`;
  await adb.command(['-s', serial, 'push', path.join(directory, 'macro_engine/native/build/fixture', abi, 'touch-fixture'), driverRemote]);
  await adb.shell(['chmod', '700', driverRemote]);
  driver = spawn(request.adb, ['-s', serial, 'shell', '-T', driverRemote], { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
  driver.stdout.on('data', data => { driverOutput += data; });
  driver.stderr.on('data', data => { driverOutput += data; });
  driverClosed = new Promise(resolve => driver.once('close', resolve));
  await waitFor(() => {
    if (driver.exitCode !== null) throw new Error(driverOutput);
    return driverOutput.includes('ANDROID_TOOLS_FIXTURE_READY');
  });
  await waitFor(async () => {
    fixturePath = parseTouchDevices(await adb.shell(['getevent', '-lp'])).find(value => value.name === 'Android Tools Macro Test')?.path;
    return fixturePath;
  });
  await delay(1500);
}

async function stimulate(gestures) {
  const context = await adb.context(fixturePath);
  const frames = gestures.flatMap(value => gestureFrames(value, context));
  const lines = frames.flatMap(frame => [...frame.events.map(event => `${frame.startMs} ${event.type} ${event.code} ${event.value}\n`), `${frame.startMs} 0 0 0\n`]);
  const before = driverOutput.split('ANDROID_TOOLS_FIXTURE_DONE').length;
  driver.stdin.write(`B ${lines.length}\n${lines.join('')}`);
  await waitFor(() => driverOutput.split('ANDROID_TOOLS_FIXTURE_DONE').length > before, frames.at(-1).startMs + 10000);
  await delay(200);
}

async function keyboardButtons() {
  const layout = await waitFor(async () => {
    const current = await keyboardCommand(adb, 'layout');
    return current.visible && current.keys.length ? current : null;
  }, 10000);
  await writeFile(path.join(folder, 'keyboard-layout.json'), JSON.stringify(layout, null, 2));
  return new Map(layout.keys.map(key => [key.label, { x: key.x, y: key.y }]));
}

await manager.init();
try {
  for (const key of ['default_input_method', 'enabled_input_methods', 'selected_input_method_subtype']) original[key] = (await adb.shell(['settings', 'get', 'secure', key])).trim();
  await adb.command(['-s', serial, 'install', '--no-incremental', '-r', path.join(directory, 'macro_engine/native/build/verifier/verifier.apk')]);
  await adb.shell(['input', 'keyevent', '224']);
  await adb.shell(['wm', 'dismiss-keyguard']);

  await test('Macro setup verifies physical recorder and framework helper without injecting input', async () => {
    await resetScreen();
    const before = await trace();
    await manager.dispatch({ ...request, action: 'setup' });
    assert.equal(manager.state, 'idle');
    assert.match(events.at(-1).message, /Macro setup complete.*Android framework/);
    assert.deepEqual(await trace(), before);
    assert.equal(await manager.store.metadata('session.json'), null);
    await keyboardRestored();
  });
  await test('Macro setup repairs disabled keyboard after simulated lost phone setup and is repeatable', async () => {
    await resetScreen();
    const before = await trace();
    await adb.shell(['pm', 'disable-user', '--user', 'current', 'local.androidtools.recorder']);
    try {
      for (let attempt = 0; attempt < 2; attempt++) {
        await manager.dispatch({ ...request, action: 'setup' });
        assert.equal(manager.state, 'idle');
        assert.match(events.at(-1).message, /Macro setup complete/);
        assert.deepEqual(await trace(), before);
        await keyboardRestored();
        assert.equal(await manager.store.metadata('session.json'), null);
      }
    } finally {
      await adb.shell(['pm', 'enable', '--user', 'current', 'local.androidtools.recorder']);
    }
  });
  await test('Dedicated keyboard repair succeeds and preserves original keyboard settings', async () => {
    await manager.deviceCommand(request, 'repair_keyboard');
    await keyboardRestored();
  });
  await test('Physical touchscreen recording initializes with read-only access', async () => {
    await resetScreen();
    await manager.begin({ ...request, captureText: false });
    assert.equal(manager.state, 'recording');
    await manager.stop();
    assert.equal(manager.state, 'idle');
  });
  await test('Physical touchscreen text recording initializes and restores keyboard on discard', async () => {
    await manager.begin({ ...request, captureText: true });
    assert.equal(manager.state, 'recording');
    await manager.stop();
    await keyboardRestored();
  });
  await test('Empty physical recording is never saved; Reset returns recorder to idle', async () => {
    const before = (await manager.store.list()).macros;
    await manager.begin({ ...request, captureText: false });
    await assert.rejects(manager.save('Must not save empty recording'), /Recording incomplete/);
    assert.equal(manager.state, 'attention');
    assert.deepEqual((await manager.store.list()).macros, before);
    await manager.stop(true); assert.equal(manager.state, 'idle');
  });
  await test('Manual keyboard selection is preserved; Restore Previous Keyboard succeeds when explicitly requested', async () => {
    await manager.begin({ ...request, captureText: true });
    await adb.shell(['settings', 'put', 'secure', 'default_input_method', original.default_input_method]);
    await manager.stop();
    assert.equal((await adb.shell(['settings', 'get', 'secure', 'default_input_method'])).trim(), original.default_input_method);
    assert.ok(manager.keyboards[serial]);
    await adb.shell(['settings', 'put', 'secure', 'default_input_method', KEYBOARD_ID]);
    await manager.deviceCommand(request, 'restore_keyboard');
    await keyboardRestored();
  });

  const gestures = [gesture(150, 258, 0), gesture(450, 258, 350, 650), gesture(500, 370, 1300), gesture(500, 370, 1500),
    { startMs: 1900, durationMs: 400, points: [{ x: 350, y: 380, atMs: 0 }, { x: 550, y: 330, atMs: 100 }, { x: 850, y: 420, atMs: 200 }, { x: 1100, y: 350, atMs: 400 }] },
    gesture(900, 2100, 2700, 500, { x: 900, y: 800 })];
  for (const raw of [false, true]) await test(`Version ${raw ? 3 : 1} tap / hold / double tap / curved path / scroll replay`, async () => {
    await resetScreen();
    const entry = await saveFixture('Gesture replay', gestures, undefined, raw);
    const value = await play(entry);
    await writeFile(path.join(folder, `gestures-v${raw ? 3 : 1}.json`), JSON.stringify(value, null, 2));
    assert.equal(value.clicks, 1); assert.equal(value.holds, 1); assert.ok(value.doubles >= 1); assert.ok(value.scrollY > 0);
    for (const expected of gestures[4].points) assert.ok(value.touches.some(touch => Math.abs(touch.x - expected.x) <= 1 && Math.abs(touch.y - expected.y) <= 1), JSON.stringify(expected));
    const hold = value.touches.findIndex(touch => touch.action === 0 && Math.abs(touch.x - 450) <= 1);
    const release = value.touches.slice(hold + 1).find(touch => touch.action === 1);
    assert.ok(Math.abs(release.time - value.touches[hold].time - 650) <= 30);
    await manager.store.remove(entry.id);
  });

  const typed = 'quotes " % & + caf\u00e9 Ti\u1ebfng Vi\u1ec7t \ud83d\ude00';
  for (const raw of [false, true]) await test(`Version ${raw ? 3 : 2} scheduled Unicode text and keyboard restoration`, async () => {
    await resetScreen();
    const entry = await saveFixture('Unicode text', [gesture(700, 183)], [{ type: 'text', name: 'text1', text: typed, startMs: 1200, durationMs: 0 }, { type: 'hide', startMs: 1800, durationMs: 0 }], raw);
    const value = await play(entry);
    assert.equal(value.text, typed); await keyboardRestored();
    await manager.store.remove(entry.id);
  });
  await test('Captured edit/delete timing, per-run override, and empty replacement preserve saved defaults', async () => {
    const entry = await saveFixture('Editable defaults', [gesture(700, 183)], [{ type: 'text', name: 'text1', text: 'aZ', startMs: 1200, durationMs: 300,
      operations: [{ kind: 'edit', atMs: 0, text: 'a' }, { kind: 'edit', atMs: 100, text: 'b' }, { kind: 'delete', atMs: 200 }, { kind: 'edit', atMs: 300, text: 'Z' }] }], true);
    await resetScreen(); const defaults = await play(entry); assert.equal(defaults.text, 'aZ');
    assert.deepEqual(defaults.edits.map(edit => edit.text), ['a', 'ab', 'a', 'aZ']);
    await resetScreen(); assert.equal((await play(entry, { text1: typed })).text, typed);
    await resetScreen(); assert.equal((await play(entry, { text1: '' })).text, '');
    assert.equal((await manager.store.get(entry.id)).recording.textSteps[0].text, 'aZ');
    await manager.store.remove(entry.id); await keyboardRestored();
  });

  await test('Active replay Stop cancels pending text; Reset verifies helpers and restores keyboard', async () => {
    await resetScreen();
    const entry = await saveFixture('Cancel pending text', [gesture(700, 183)], [{ type: 'text', name: 'text1', text: 'MUST NOT APPEAR', startMs: 5000, durationMs: 0 }], true);
    await manager.play({ ...request, macroId: entry.id });
    await waitFor(async () => (await trace()).touches.some(touch => touch.action === 1));
    await manager.stop(); assert.equal(manager.state, 'attention');
    await manager.stop(true); assert.equal(manager.state, 'idle');
    await delay(5200); assert.equal((await trace()).text, '');
    await keyboardRestored(); await manager.store.remove(entry.id);
  });

  await test('Framework hardware-key and wheel frames reach the verifier', async () => {
    await resetScreen();
    const entry = await saveFixture('Keys and wheel', [gesture(900, 900)], undefined, true);
    const stored = await manager.store.get(entry.id);
    stored.recording.frames.push(
      { startMs: 300, events: [{ type: 1, code: 42, value: 1 }] },
      { startMs: 350, events: [{ type: 1, code: 59, value: 1 }] },
      { startMs: 400, events: [{ type: 1, code: 59, value: 0 }] },
      { startMs: 450, events: [{ type: 1, code: 42, value: 0 }] },
      { startMs: 550, events: [{ type: 2, code: 8, value: -1 }] },
    );
    const filename = path.join(folder, 'keys-wheel.json');
    await writeFile(filename, JSON.stringify(stored.recording));
    const imported = await manager.import({ ...request, filename, name: 'Keys and wheel import' });
    const value = await play(imported);
    assert.deepEqual(value.keys.filter(key => key.code === 131).map(key => key.action), [0, 1]);
    assert.ok(value.keys.find(key => key.code === 131 && key.action === 0).meta & 1);
    assert.ok(value.wheels.some(wheel => wheel.vertical === -1));
    await manager.store.remove(entry.id); await manager.store.remove(imported.id);
  });

  await test('Stopping a held framework touch sends ACTION_CANCEL before reset', async () => {
    await resetScreen();
    const entry = await saveFixture('Cancel held finger', [gesture(900, 380, 0, 8000)], undefined, true);
    await manager.play({ ...request, macroId: entry.id });
    await waitFor(async () => (await trace()).touches.some(touch => touch.action === 0));
    await manager.stop();
    assert.equal(manager.state, 'attention');
    assert.equal((await trace()).touches.at(-1).action, 3);
    await manager.stop(true); await manager.store.remove(entry.id);
  });

  await test('Unsupported framework key rejects batch before any gesture is injected', async () => {
    await resetScreen();
    const entry = await saveFixture('Unsupported key', [gesture(150, 258)], undefined, true);
    const recording = (await manager.store.get(entry.id)).recording;
    recording.frames.push({ startMs: 500, events: [{ type: 1, code: 767, value: 1 }] }, { startMs: 550, events: [{ type: 1, code: 767, value: 0 }] });
    const filename = path.join(folder, 'unsupported-key.json');
    await writeFile(filename, JSON.stringify(recording));
    const imported = await manager.import({ ...request, filename, name: 'Unsupported key import' });
    await manager.play({ ...request, macroId: imported.id });
    await manager.session.task;
    assert.equal(manager.state, 'attention'); assert.equal((await trace()).touches.length, 0);
    await manager.stop(true); await manager.store.remove(entry.id); await manager.store.remove(imported.id);
  });

  await test('Worker crash during real scheduled replay recovers original phone and cancels text', async () => {
    await resetScreen();
    const entry = await saveFixture('Crash recovery', [gesture(700, 183)], [{ type: 'text', name: 'text1', text: 'MUST NOT APPEAR', startMs: 6500, durationMs: 0 }], true);
    await manager.store.unlock();
    let child;
    let recovered = false;
    try {
      const workerUrl = new URL('../worker.mjs', import.meta.url).href;
      child = spawn(process.execPath, ['--input-type=module', '-e', `import {runWorker} from ${JSON.stringify(workerUrl)};await runWorker(${JSON.stringify({ root: manager.store.root, assets })});`], { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
      const messages = [];
      createInterface({ input: child.stdout }).on('line', line => messages.push(JSON.parse(line)));
      child.stderr.resume();
      await waitFor(() => messages.some(message => message.type === 'ready'));
      child.stdin.write(`${JSON.stringify({ id: 'play', action: 'play', ...request, macroId: entry.id })}\n`);
      await waitFor(async () => (await trace()).touches.some(touch => touch.action === 1));
      const exited = new Promise(resolve => child.once('exit', resolve));
      child.kill(); await exited;
      await manager.init(); recovered = true;
      assert.equal(manager.state, 'attention');
      await manager.stop(true);
      await delay(6800); assert.equal((await trace()).text, ''); await keyboardRestored();
      await manager.store.remove(entry.id);
    } finally {
      if (child && child.exitCode === null && child.signalCode === null) { const exited = new Promise(resolve => child.once('exit', resolve)); child.kill(); await exited; }
      if (!recovered) await manager.init();
    }
  });

  await test('Recovery terminates only its live framework process and removes owned helper files', async () => {
    const { context } = await adb.probe();
    let replay;
    try {
      replay = await adb.openReplay(context);
      await replay.ready;
      assert.equal(replay.closed, false);
      await adb.cleanup();
      await waitFor(() => replay.closed);
      for (const remote of adb.marker.helpers) await adb.shell(['test', '!', '-e', remote]);
    } finally { await replay?.close(); await adb.cleanup(); }
  });

  await test('Kernel-backed fixture creates transient touchscreen without root or permission changes', startDriver);
  if (fixturePath) {
    let recorded;
    await test('Real raw capture / Stop & Save / rename / export / import / replay / delete', async () => {
      await resetScreen();
      await manager.begin({ ...request, captureText: false });
      await stimulate([gesture(150, 258, 150), gesture(450, 258, 500, 650), gesture(900, 2100, 1400, 500, { x: 900, y: 800 })]);
      assert.equal((await trace()).clicks, 1);
      recorded = await manager.save('Captured kernel input');
      const source = (await manager.store.get(recorded.id)).recording;
      assert.equal(source.version, 3); assert.equal(source.complete, true); assert.equal(source.gestures.length, 3); assert.ok(source.frames.length > 0);
      await manager.dispatch({ action: 'rename', macroId: recorded.id, name: 'Renamed recording' });
      const filename = path.join(folder, 'captured-touch.json');
      await manager.dispatch({ action: 'export', macroId: recorded.id, filename });
      assert.deepEqual(JSON.parse(await readFile(filename, 'utf8')), source);
      const imported = await manager.import({ ...request, filename, name: 'Imported recording' });
      await resetScreen(); const value = await play(imported);
      assert.equal(value.clicks, 1); assert.equal(value.holds, 1); assert.ok(value.scrollY > 0);
      await manager.dispatch({ action: 'delete', macroId: recorded.id });
      await manager.dispatch({ action: 'delete', macroId: imported.id });
    });
    await test('Live keyboard capture filters keyboard touches and replays edited text', async () => {
      await resetScreen();
      await manager.begin({ ...request, captureText: true });
      await stimulate([gesture(700, 183, 100)]);
      const buttons = await keyboardButtons();
      for (const label of ['a', 'b', 'Del', 'c', 'Hide']) assert.ok(buttons.has(label), `Missing keyboard button ${label}`);
      await stimulate(['a', 'b', 'Del', 'c', 'Hide'].map((label, index) => { const point = buttons.get(label); return gesture(point.x, point.y, 100 + index * 200); }));
      assert.equal((await trace()).text, 'ac');
      const entry = await manager.save('Captured keyboard edits');
      const recording = (await manager.store.get(entry.id)).recording;
      assert.ok(recording.diagnostics.keyboardGesturesSkipped >= 5);
      assert.equal(recording.textSteps.find(step => step.type === 'text').text, 'ac');
      await resetScreen(); assert.equal((await play(entry)).text, 'ac');
      await resetScreen(); assert.equal((await play(entry, { text1: typed })).text, typed);
      await writeFile(path.join(folder, 'captured-text.json'), JSON.stringify(recording, null, 2));
      await manager.store.remove(entry.id); await keyboardRestored();
    });
  }
} finally {
  await manager.stop(true).catch(error => console.error(error.message));
  await manager.store.unlock();
  if (driver) { driver.stdin.end(); await Promise.race([driverClosed, delay(5000).then(() => driver.kill())]); }
  if (driverRemote) await adb.shell(['rm', '-f', driverRemote]).catch(() => {});
  fixturePath = undefined;
  await adb.shell(['rm', '-f', '/data/local/tmp/android-tools-verify-ui.xml']).catch(() => {});
  await keyboardRestored();
  await assert.rejects(access(path.join(folder, 'library/session.json')));
  await assert.rejects(access(path.join(folder, 'library/worker.lock')));
  assert.ok(!parseTouchDevices(await adb.shell(['getevent', '-lp'])).some(value => value.name === 'Android Tools Macro Test'));
  await writeFile(path.join(folder, 'results.json'), JSON.stringify({ serial, folder, original, results, events, cleanup: 'PASS' }, null, 2));
  console.log(`RESULTS ${folder}`);
  console.log(`SUMMARY ${results.filter(value => value.status === 'PASS').length}/${results.length}`);
  if (!results.length || results.some(value => value.status === 'FAIL')) process.exitCode = 1;
}
