import { execFile, spawn } from 'node:child_process';
import { promisify } from 'node:util';

const execute = promisify(execFile);

export function quote(value) {
  return `'${String(value).replaceAll("'", "'\\''")}'`;
}

export function parseDevices(output) {
  return output.split(/\r?\n/).flatMap(line => {
    if (!line.trim() || line.startsWith('List of devices') || line.startsWith('*')) return [];
    const [serial, state, ...details] = line.trim().split(/\s+/);
    return [{ serial, state, model: details.find(part => part.startsWith('model:'))?.slice(6) ?? '' }];
  });
}

export function chooseDevice(devices, requested) {
  const matches = requested ? devices.filter(device => device.serial === requested) : devices;
  if (matches.length !== 1) {
    throw new Error(requested ? `Device ${requested} not found.` : 'Connect exactly one device, or use --serial SERIAL.');
  }
  if (matches[0].state !== 'device') {
    throw new Error(`Device is ${matches[0].state}. Unlock phone and approve USB debugging, then retry.`);
  }
  return matches[0];
}

export function parseTouchDevices(output) {
  return output.split(/(?=add device \d+:)/).flatMap(block => {
    const path = block.match(/^add device \d+:\s*(\/dev\/input\/event\d+)/)?.[1];
    const axis = name => {
      const match = block.match(new RegExp(`${name}\\s*:\\s*value\\s+(-?\\d+),\\s*min\\s+(-?\\d+),\\s*max\\s+(-?\\d+)`));
      return match ? { min: Number(match[2]), max: Number(match[3]) } : undefined;
    };
    const x = axis('ABS_MT_POSITION_X');
    const y = axis('ABS_MT_POSITION_Y');
    if (!path || !x || !y || !block.includes('ABS_MT_TRACKING_ID') || !block.includes('ABS_MT_SLOT')) return [];
    if (x.max <= x.min || y.max <= y.min) return [];
    return [{ path, name: block.match(/name:\s*"([^"]+)"/)?.[1] ?? path, x, y, direct: block.includes('INPUT_PROP_DIRECT') }];
  });
}

export function chooseTouch(devices, requested) {
  const matches = requested ? devices.filter(device => device.path === requested) : devices.filter(device => device.direct);
  if (matches.length !== 1) {
    throw new Error('Cannot uniquely select a direct, Type B touchscreen. Use --touch-device /dev/input/eventN if needed.');
  }
  return matches[0];
}

export function parseDisplay(sizeOutput, inputOutput) {
  const sizes = [...sizeOutput.matchAll(/(?:Physical|Override) size:\s*(\d+)x(\d+)/g)];
  const rotationMatch = inputOutput.match(/SurfaceOrientation:\s*([0-3])/);
  const viewport = inputOutput.match(/DisplayViewport\[id=0\][\s\S]*?Transform \(ROT_(0|90|180|270)\)/);
  if (!sizes.length || (!rotationMatch && !viewport)) throw new Error('Cannot read screen size/rotation; refusing to guess.');
  const naturalWidth = Number(sizes.at(-1)[1]);
  const naturalHeight = Number(sizes.at(-1)[2]);
  const rotation = rotationMatch ? Number(rotationMatch[1]) : Number(viewport[1]) / 90;
  if (naturalWidth < 1 || naturalHeight < 1) throw new Error('Invalid display size.');
  return {
    width: rotation % 2 ? naturalHeight : naturalWidth,
    height: rotation % 2 ? naturalWidth : naturalHeight,
    rotation,
  };
}

export class Adb {
  constructor({ serial, executable = process.env.ADB_PATH || 'adb', signal } = {}) {
    this.serial = serial;
    this.executable = executable;
    this.signal = signal;
  }

  async command(args, options = {}) {
    const signal = Object.hasOwn(options, 'signal') ? options.signal : this.signal;
    const timeout = options.timeout ?? 15000;
    try {
      const pending = execute(this.executable, args, { encoding: 'utf8', maxBuffer: 8 * 1024 * 1024, timeout, signal, windowsHide: true });
      pending.child.stdin?.end();
      const { stdout } = await pending;
      return stdout;
    } catch (error) {
      if (signal?.aborted) throw signal.reason ?? error;
      if (error.code === 'ENOENT') throw new Error('adb not found. Add Android platform-tools to PATH or set ADB_PATH.');
      throw new Error(`ADB command failed: ${(error.stderr || error.message).trim()}`, { cause: error });
    }
  }

  shell(args, options) {
    if (!this.serial) throw new Error('Device must be selected before shell access.');
    return this.command(['-s', this.serial, 'shell', '-T', '-n', args.map(quote).join(' ')], options);
  }

  async select(serial) {
    const device = chooseDevice(parseDevices(await this.command(['devices', '-l'])), serial);
    this.serial = device.serial;
    return device;
  }

  async display() {
    const [size, input] = await Promise.all([this.shell(['wm', 'size']), this.shell(['dumpsys', 'input'])]);
    return parseDisplay(size, input);
  }

  async context(touchPath) {
    const [display, output] = await Promise.all([this.display(), this.shell(['getevent', '-lp'])]);
    return { serial: this.serial, ...display, touch: chooseTouch(parseTouchDevices(output), touchPath) };
  }

  stream(touchPath) {
    if (!/^\/dev\/input\/event\d+$/.test(touchPath) || !this.serial) throw new Error('Invalid touchscreen path.');
    return spawn(this.executable, ['-s', this.serial, 'shell', '-tt', `exec getevent -t ${quote(touchPath)}`], { stdio: ['ignore', 'pipe', 'pipe'], windowsHide: true });
  }

  input(args, options) {
    return this.shell(['input', 'touchscreen', ...args.map(String)], options);
  }
}

export function assertSameContext(expected, actual) {
  for (const field of ['serial', 'width', 'height', 'rotation']) {
    if (expected[field] !== actual[field]) throw new Error(`Device ${field} changed. Restore recorded device/display before replay.`);
  }
  for (const field of ['path', 'name']) {
    if (expected.touch[field] !== actual.touch[field]) throw new Error('Touchscreen device changed. Make a fresh recording.');
  }
  for (const axis of ['x', 'y']) {
    if (expected.touch[axis].min !== actual.touch[axis].min || expected.touch[axis].max !== actual.touch[axis].max) {
      throw new Error('Touchscreen coordinate range changed. Make a fresh recording.');
    }
  }
}

