import test from 'node:test';
import assert from 'node:assert/strict';
import { Adb, assertSameContext, chooseDevice, chooseTouch, parseDevices, parseDisplay, parseTouchDevices, quote } from '../../simulator/adb.js';
import { context } from './helpers.js';

test('selects exactly one authorized device; never falls back to another phone', () => {
  const devices = parseDevices('List of devices attached\nPHONE device usb:1 model:Test_Phone\n');
  assert.equal(chooseDevice(devices).serial, 'PHONE');
  assert.equal(devices[0].model, 'Test_Phone');
  assert.throws(() => chooseDevice([]), /exactly one/);
  assert.throws(() => chooseDevice([...devices, { serial: 'OTHER', state: 'device' }]), /exactly one/);
  assert.throws(() => chooseDevice(devices, 'MISSING'), /not found/);
  assert.throws(() => chooseDevice([{ serial: 'PHONE', state: 'unauthorized' }]), /approve/);
});

test('selects direct touchscreen, not similarly named touchpad', () => {
  const block = (path, name, property) => `add device 1: ${path}\n  name: "${name}"\n ABS_MT_SLOT\n ABS_MT_TRACKING_ID\n ABS_MT_POSITION_X : value 0, min 10, max 1010, fuzz 0\n ABS_MT_POSITION_Y : value 0, min 20, max 2020, fuzz 0\n ${property}\n`;
  const devices = parseTouchDevices(block('/dev/input/event1', 'touchpad', 'INPUT_PROP_POINTER') + block('/dev/input/event0', 'screen', 'INPUT_PROP_DIRECT'));
  assert.equal(devices.length, 2);
  assert.equal(chooseTouch(devices).path, '/dev/input/event0');
  assert.deepEqual(chooseTouch(devices).x, { min: 10, max: 1010 });
  assert.throws(() => chooseTouch([]), /uniquely/);
  assert.throws(() => chooseTouch([...devices, { ...devices[1], path: '/dev/input/event9' }]), /uniquely/);
});

test('display handles override dimensions and rotation; rejects unknown geometry', () => {
  assert.deepEqual(parseDisplay('Physical size: 1440x2960\nOverride size: 720x1480', 'SurfaceOrientation: 1'), { width: 1480, height: 720, rotation: 1 });
  assert.throws(() => parseDisplay('Physical size: 1440x2960', ''), /refusing to guess/);
  assert.throws(() => parseDisplay('', 'SurfaceOrientation: 0'), /refusing to guess/);
});

test('replay pins serial, touchscreen, resolution, rotation and axis ranges', () => {
  assert.doesNotThrow(() => assertSameContext(context, structuredClone(context)));
  for (const field of ['serial', 'width', 'height', 'rotation']) {
    const changed = structuredClone(context);
    changed[field] = field === 'serial' ? 'OTHER' : changed[field] + 1;
    assert.throws(() => assertSameContext(context, changed), /changed/);
  }
  const changed = structuredClone(context);
  changed.touch.x.max += 1;
  assert.throws(() => assertSameContext(context, changed), /range changed/);
});

test('Android 14 LDPlayer default viewport supplies verified rotation', () => {
  assert.deepEqual(parseDisplay('Physical size: 1280x720', 'DisplayViewport[id=0]\n Width=1280, Height=720\n Transform (ROT_0) (IDENTITY)'), { width: 1280, height: 720, rotation: 0 });
  assert.deepEqual(parseDisplay('Physical size: 1280x720', 'DisplayViewport[id=0]\n Transform (ROT_90)'), { width: 720, height: 1280, rotation: 1 });
});

test('remote arguments are shell quoted', () => {
  assert.equal(quote("a'b; echo unsafe"), "'a'\\''b; echo unsafe'");
});

test('cleanup can explicitly bypass aborted parent signal', async () => {
  const controller = new AbortController();
  controller.abort(new Error('cancelled'));
  const adb = new Adb({ executable: process.execPath, signal: controller.signal });
  await assert.rejects(adb.command(['-e', 'process.stdout.write("no")']), /cancelled/);
  assert.equal(await adb.command(['-e', 'process.stdout.write("cleanup")'], { signal: undefined }), 'cleanup');
});

