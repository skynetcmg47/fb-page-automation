import test from 'node:test';
import assert from 'node:assert/strict';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { readFile } from 'node:fs/promises';
import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';
import { PassThrough } from 'node:stream';
import { PhoneAdb } from '../device.js';
import { context } from './simulator/helpers.js';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

function phone() {
  const calls = []; const marker = { helpers: [] };
  const adb = new PhoneAdb({ executable: path.join(root, 'tools', 'scrcpy', 'adb.exe'), serial: 'TEST_PHONE',
    assets: path.join(root, 'tools', 'macros'), marker, persist: async () => { calls.push('persist'); } });
  adb.select = async () => { calls.push('select'); };
  adb.context = async () => structuredClone(context);
  adb.command = async args => { calls.push(args); return ''; };
  return { adb, calls, marker };
}

test('bundled keyboard and all ABI helpers match copied asset hashes', async () => {
  const manifest = JSON.parse(await readFile(path.join(root, 'macro_engine', 'assets.json'), 'utf8'));
  assert.equal(manifest.files.length, 10);
  for (const asset of manifest.files) {
    assert.ok(!asset.path.includes('..'));
    const contents = await readFile(path.join(root, 'tools', 'macros', asset.path));
    assert.equal(createHash('sha256').update(contents).digest('hex'), asset.sha256, asset.path);
  }
});

test('phone preflight checks model, supported ABI, helper files and input permissions', async () => {
  const { adb, calls } = phone();
  adb.shell = async args => args.at(-1) === 'ro.product.model' ? 'MODEL' : 'arm64-v8a';
  assert.equal((await adb.probe()).model, 'MODEL');
  assert.equal(adb.abi, 'arm64-v8a');
  assert.ok(calls.some(value => Array.isArray(value) && value.at(-1).includes('test -r')));
  assert.ok(!calls.some(value => Array.isArray(value) && value.at(-1).includes('test -w')));
  adb.command = async () => { throw new Error('Denied'); };
  await assert.rejects(adb.probe(), /Touchscreen read access denied/);
});

function replayChild() {
  const child = new EventEmitter();
  child.stdin = new PassThrough(); child.stdout = new PassThrough(); child.stderr = new PassThrough();
  child.stdin.once('finish', () => child.emit('close', 0));
  child.kill = () => child.emit('close', 1);
  queueMicrotask(() => child.stdout.write('STUDIO_REPLAY_READY 1234\n'));
  return child;
}

test('read-only phones use framework replay after verifying no touches or keys are held', async () => {
  const { adb, calls } = phone();
  adb.command = async () => { throw new Error('Write denied'); };
  adb.checkReleased = async () => { calls.push('released'); };
  adb.deploy = async name => { calls.push(name); return '/owned/helper'; };
  adb.launchFramework = (remote, selected) => { assert.equal(selected, context); return replayChild(); };
  const replay = await adb.openReplay(context);
  await replay.ready;
  assert.equal(adb.replayBackend, 'framework');
  assert.deepEqual(calls, ['released', 'touch-framework.jar']);
  await replay.close();
});

test('writable phones keep exact native raw-event replay', async () => {
  const { adb, calls } = phone();
  adb.deploy = async name => { calls.push(name); return '/owned/helper'; };
  adb.launch = (remote, selected) => { assert.equal(selected, context.touch.path); return replayChild(); };
  adb.checkReleased = async () => { throw new Error('Native helper checks release itself'); };
  const replay = await adb.openReplay(context);
  await replay.ready;
  assert.equal(adb.replayBackend, 'native');
  assert.ok(calls.includes('touch-replay'));
  await replay.close();
});

test('cancellation and held contacts prevent framework deployment', async () => {
  const { adb, calls } = phone();
  const controller = new AbortController(); controller.abort(new Error('Canceled'));
  await assert.rejects(adb.openReplay(context, controller.signal), /Canceled/);
  assert.deepEqual(calls, []);
  adb.command = async () => { throw new Error('Write denied'); };
  adb.checkReleased = async () => { throw new Error('Finger touching screen'); };
  await assert.rejects(adb.openReplay(context), /Finger touching screen/);
  assert.deepEqual(calls, []);
});

test('framework recovery checks unique process identity instead of killing unrelated Java processes', async () => {
  const { adb, calls, marker } = phone();
  marker.helpers = ['/data/local/tmp/android-tools-12345678-1234-1234-1234-123456789abc-touch-framework.jar'];
  await adb.cleanup();
  const script = calls.find(value => Array.isArray(value)).at(-1);
  assert.ok(script.includes('/proc/$pid/cmdline'));
  assert.ok(script.includes('[ "$name" != "$expected" ] || owned=1'));
  assert.ok(!script.includes('killall'));
  await assert.rejects(adb.deploy('../unrelated'), /Invalid macro helper name/);
});

test('unsupported CPU and missing helpers fail before permission changes or session start', async () => {
  const { adb, calls } = phone();
  adb.shell = async args => args.at(-1) === 'ro.product.model' ? 'MODEL' : 'unsupported';
  await assert.rejects(adb.probe(), /Unsupported recorder ABI/);
  adb.shell = async args => args.at(-1) === 'ro.product.model' ? 'MODEL' : 'arm64-v8a';
  adb.assets = path.join(root, 'macro_engine', 'missing-assets');
  await assert.rejects(adb.probe(), /Macro helper missing/);
  assert.ok(calls.every(value => typeof value === 'string'));
});

test('helper recovery identity persists before push and native execution', async () => {
  const { adb, calls, marker } = phone();
  adb.abi = 'arm64-v8a'; adb.shell = async args => { calls.push(args); };
  const remote = await adb.deploy('touch-stream');
  assert.equal(marker.helpers[0], remote); assert.equal(calls[0], 'persist');
  assert.equal(calls[1][2], 'push'); assert.match(remote, /^\/data\/local\/tmp\/android-tools-/);
});

test('recovery cleanup targets only owned executables and refuses arbitrary paths', async () => {
  const { adb, calls, marker } = phone();
  marker.helpers = ['/data/local/tmp/android-tools-12345678-1234-1234-1234-123456789abc-touch-stream'];
  await adb.cleanup();
  const script = calls.find(value => Array.isArray(value)).at(-1);
  assert.ok(script.includes('readlink "/proc/$pid/exe"'));
  assert.ok(script.includes('[ "$exe" = "$file" ]'));
  assert.ok(!script.includes('pkill'));
  marker.helpers = ['/data/local/tmp/unrelated'];
  await assert.rejects(adb.cleanup(), /Invalid recovery helper path/);
});

test('text replay token is persisted before uploading schedule to phone', async () => {
  const { adb, marker, calls } = phone();
  await adb.shell(['content', 'call', '--uri', 'content://local.androidtools.recorder.bridge',
    '--method', 'load-playback', '--extra', 'token:s:session-123', '--extra', 'payload:s:c2FmZQ==']);
  assert.equal(marker.playbackToken, 'session-123'); assert.equal(calls[0], 'persist');
  assert.ok(Array.isArray(calls[1]));
});
