import path from 'node:path';
import { readFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { randomUUID } from 'node:crypto';
import { Adb, quote } from './simulator/adb.js';
import { TouchReplay } from './simulator/touch-replay.js';

export function assertCompatible(recording, target, model, recordedModel) {
  if (recordedModel && recordedModel !== model) throw new Error('Phone model differs from recorded phone.');
  for (const field of ['width', 'height', 'rotation']) {
    if (recording.device[field] !== target[field]) throw new Error(`Recording ${field} differs from selected phone. No coordinate scaling is supported.`);
  }
  if (recording.device.touch.name !== target.touch.name) throw new Error('Touchscreen identity differs from recording.');
  for (const axis of ['x', 'y']) {
    if (['min', 'max'].some(field => recording.device.touch[axis][field] !== target.touch[axis][field])) {
      throw new Error('Touchscreen coordinate range differs from recording.');
    }
  }
}

export class PhoneAdb extends Adb {
  constructor({ executable, serial, assets, marker, persist }) {
    super({ executable, serial });
    this.assets = assets; this.marker = marker; this.persist = persist;
    this.touchStateProtocol = true;
  }
  async probe() {
    await this.select(this.serial);
    const context = await this.context();
    const model = (await this.shell(['getprop', 'ro.product.model'])).trim();
    if (!model) throw new Error('Cannot read phone model.');
    const abi = (await this.shell(['getprop', 'ro.product.cpu.abi'])).trim();
    if (!['arm64-v8a', 'armeabi-v7a', 'x86', 'x86_64'].includes(abi)) throw new Error(`Unsupported recorder ABI: ${abi}`);
    this.abi = abi;
    for (const name of ['touch-stream', 'touch-replay']) {
      await readFile(path.join(this.assets, 'touch', abi, name)).catch(() => { throw new Error(`Macro helper missing: ${name} (${abi}). Restore tools/macros bundle.`); });
    }
    await readFile(path.join(this.assets, 'touch-framework.jar')).catch(() => {
      throw new Error('Framework replay helper missing. Restore tools/macros/touch-framework.jar.');
    });
    await this.command(['-s', this.serial, 'shell', '-T', '-n', `test -r ${quote(context.touch.path)}`])
      .catch(() => { throw new Error('Touchscreen read access denied. This phone must allow ADB shell to read its input device. Root and permissions are never changed automatically.'); });
    return { context, model };
  }
  async shell(args, options) {
    if (args[0] === 'content' && args[5] === 'load-playback') {
      const encoded = args.find(value => value.startsWith('token:s:'));
      const token = encoded?.slice('token:s:'.length);
      if (!token || !/^[A-Za-z0-9-]{1,64}$/.test(token)) throw new Error('Invalid playback recovery token.');
      if (this.marker.playbackToken !== token) {
        this.marker.playbackToken = token;
        await this.persist();
      }
    }
    return super.shell(args, options);
  }
  async deploy(name) {
    if (!['touch-stream', 'touch-replay', 'touch-framework.jar'].includes(name)) throw new Error('Invalid macro helper name.');
    if (!this.abi) this.abi = (await this.shell(['getprop', 'ro.product.cpu.abi'])).trim();
    if (!['arm64-v8a', 'armeabi-v7a', 'x86', 'x86_64'].includes(this.abi)) throw new Error('Unsupported macro helper ABI.');
    const binary = name === 'touch-framework.jar' ? path.join(this.assets, name) : path.join(this.assets, 'touch', this.abi, name);
    const remote = `/data/local/tmp/android-tools-${randomUUID()}-${name}`;
    this.marker.helpers.push(remote); await this.persist();
    await this.command(['-s', this.serial, 'push', binary, remote]);
    await this.shell(['chmod', '700', remote]);
    return remote;
  }
  launch(remote, touchPath) {
    if (!/^\/dev\/input\/event\d+$/.test(touchPath)) throw new Error('Invalid touchscreen path.');
    const command = `echo $$ > ${quote(`${remote}.pid`)} && exec ${quote(remote)} ${quote(touchPath)}`;
    return spawn(this.executable, ['-s', this.serial, 'shell', '-T', command],
      { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
  }
  async prepareTouchStream() { this.streamExecutable = await this.deploy('touch-stream'); }
  stream(touchPath) { return this.launch(this.streamExecutable, touchPath); }
  async checkReleased(context, signal) {
    signal?.throwIfAborted();
    await this.prepareTouchStream();
    const child = this.stream(context.touch.path);
    let output = '';
    let error = '';
    let killTimer;
    const stop = () => {
      child.stdin.end();
      killTimer ??= setTimeout(() => child.kill(), 5000);
    };
    const timer = setTimeout(stop, 10000);
    signal?.addEventListener('abort', stop, { once: true });
    try {
      await new Promise((resolve, reject) => {
        child.stdin.on('error', reject);
        child.once('error', reject);
        child.stderr.on('data', data => { error = (error + data).slice(-2000); });
        child.stdout.on('data', data => {
          output += data;
          if (output.includes('\n')) stop();
        });
        child.once('close', code => {
          if (code !== 0 || !output.startsWith('STUDIO_TOUCH_STATE ')) {
            reject(new Error(`Cannot verify released touchscreen. Lift fingers and release keys. ${error.trim()}`));
          } else resolve();
        });
      });
      signal?.throwIfAborted();
    } finally { clearTimeout(timer); clearTimeout(killTimer); signal?.removeEventListener('abort', stop); }
  }
  launchFramework(remote, context) {
    const identity = path.posix.basename(remote, '.jar');
    const args = [context.width, context.height, context.rotation,
      context.touch.x.min, context.touch.x.max, context.touch.y.min, context.touch.y.max].map(value => quote(String(value)));
    const command = `echo $$ > ${quote(`${remote}.pid`)} && CLASSPATH=${quote(remote)} exec app_process /system/bin --nice-name=${quote(identity)} local.androidtools.replay.TouchReplay ${args.join(' ')}`;
    return spawn(this.executable, ['-s', this.serial, 'shell', '-T', command],
      { stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
  }
  async openReplay(context, signal) {
    signal?.throwIfAborted();
    const writable = await this.command(['-s', this.serial, 'shell', '-T', '-n', `test -w ${quote(context.touch.path)}`])
      .then(() => true, () => false);
    if (!writable) await this.checkReleased(context, signal);
    this.replayBackend = writable ? 'native' : 'framework';
    const remote = await this.deploy(writable ? 'touch-replay' : 'touch-framework.jar');
    signal?.throwIfAborted();
    return new TouchReplay(writable ? this.launch(remote, context.touch.path) : this.launchFramework(remote, context), { signal });
  }
  async cleanup() {
    await this.select(this.serial);
    for (const remote of this.marker.helpers) {
      if (!/^\/data\/local\/tmp\/android-tools-[0-9a-f-]{36}-touch-(stream|replay|framework\.jar)$/.test(remote)) {
        throw new Error('Invalid recovery helper path; cleanup refused.');
      }
      const script = `file=${quote(remote)}; pid=$(cat "$file.pid" 2>/dev/null); ` +
        'case "$pid" in ""|*[!0-9]*) ;; *) ' +
        'if kill -0 "$pid" 2>/dev/null; then ' +
        'exe=$(readlink "/proc/$pid/exe") || exit 1; ' +
        'owned=0; if [ "$exe" = "$file" ]; then owned=1; ' +
        'else case "$file" in *-touch-framework.jar) ' +
        'name=$(tr "\\000" "\\n" < "/proc/$pid/cmdline" | head -n 1) || exit 1; ' +
        'expected=${file##*/}; expected=${expected%.jar}; [ "$name" != "$expected" ] || owned=1;; esac; fi; ' +
        'if [ "$owned" = 1 ]; then kill -TERM "$pid" || exit 1; ' +
        'count=0; while kill -0 "$pid" 2>/dev/null; do count=$((count+1)); ' +
        '[ "$count" -lt 5 ] || exit 1; sleep 1; done; fi; fi;; esac; ' +
        'rm -f "$file.pid" "$file"';
      await this.command(['-s', this.serial, 'shell', '-T', '-n', script], { timeout: 12000 });
    }
  }
}
