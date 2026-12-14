package local.androidtools.replay;

import android.os.Process;
import android.os.SystemClock;
import android.view.InputEvent;
import android.view.InputDevice;
import android.view.KeyEvent;
import android.view.MotionEvent;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.reflect.Method;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;

public final class TouchReplay {
    private final ArrayBlockingQueue<String> lines = new ArrayBlockingQueue<>(4096);
    private volatile boolean disconnected;
    private final Object manager;
    private final Method inject;
    private final int width, height, rotation, minX, maxX, minY, maxY;
    private final int[] horizontal = new int[32];
    private final int[] vertical = new int[32];
    private final int[] tracking = new int[32];
    private final Map<Integer, Long> heldKeys = new HashMap<>();
    private int slot;
    private boolean touching;
    private long downTime;
    private float lastX, lastY;
    private int wheel, horizontalWheel;
    private int lockedMeta;

    private TouchReplay(String[] args) throws Exception {
        if (args.length != 7) throw new IllegalArgumentException("Invalid display arguments");
        width = Integer.parseInt(args[0]); height = Integer.parseInt(args[1]); rotation = Integer.parseInt(args[2]);
        minX = Integer.parseInt(args[3]); maxX = Integer.parseInt(args[4]); minY = Integer.parseInt(args[5]); maxY = Integer.parseInt(args[6]);
        if (width < 1 || width > 32768 || height < 1 || height > 32768 || rotation < 0 || rotation > 3 || minX >= maxX || minY >= maxY) throw new IllegalArgumentException("Invalid display ranges");
        Arrays.fill(horizontal, minX); Arrays.fill(vertical, minY); Arrays.fill(tracking, -1);
        Class<?> type;
        try { type = Class.forName("android.hardware.input.InputManagerGlobal"); }
        catch (ClassNotFoundException error) { type = Class.forName("android.hardware.input.InputManager"); }
        manager = type.getMethod("getInstance").invoke(null);
        inject = type.getMethod("injectInputEvent", InputEvent.class, int.class);
    }

    private static final class Event {
        final long at;
        final int type, code, value;
        Event(String line) {
            String[] parts = line.trim().split("\\s+");
            if (parts.length != 4) throw new IllegalArgumentException("Invalid input event");
            double offset = Double.parseDouble(parts[0]);
            if (!Double.isFinite(offset) || offset < 0 || offset > 86400000) throw new IllegalArgumentException("Invalid event time");
            at = Math.round(offset); type = Integer.parseInt(parts[1]); code = Integer.parseInt(parts[2]); value = Integer.parseInt(parts[3]);
        }
    }

    private void readInput() {
        try (BufferedReader input = new BufferedReader(new InputStreamReader(System.in, "UTF-8"))) {
            String line;
            while ((line = input.readLine()) != null) {
                if (line.length() > 256) throw new IllegalArgumentException("Input line too long");
                lines.put(line);
            }
        } catch (Exception error) {
            System.err.println("Replay input channel closed");
        } finally { disconnected = true; }
    }

    private String nextLine() throws Exception {
        while (true) {
            String line = lines.poll(25, TimeUnit.MILLISECONDS);
            if (line != null) return line;
            if (disconnected) return null;
        }
    }

    private void send(InputEvent event) throws Exception {
        if (!Boolean.TRUE.equals(inject.invoke(manager, event, 2))) throw new IllegalStateException("Android rejected injected input");
    }

    private void motion(int action, long at, float x, float y, int source, int verticalScroll, int horizontalScroll) throws Exception {
        MotionEvent.PointerProperties properties = new MotionEvent.PointerProperties();
        properties.id = 0; properties.toolType = source == InputDevice.SOURCE_MOUSE ? MotionEvent.TOOL_TYPE_MOUSE : MotionEvent.TOOL_TYPE_FINGER;
        MotionEvent.PointerCoords coordinates = new MotionEvent.PointerCoords();
        coordinates.x = x; coordinates.y = y; coordinates.pressure = action == MotionEvent.ACTION_UP || action == MotionEvent.ACTION_CANCEL ? 0 : 1; coordinates.size = 0.1f;
        coordinates.setAxisValue(MotionEvent.AXIS_VSCROLL, verticalScroll);
        coordinates.setAxisValue(MotionEvent.AXIS_HSCROLL, horizontalScroll);
        MotionEvent event = MotionEvent.obtain(downTime, at, action, 1, new MotionEvent.PointerProperties[]{properties}, new MotionEvent.PointerCoords[]{coordinates}, 0, 0, 1, 1, 0, 0, source, 0);
        try { send(event); } finally { event.recycle(); }
    }

    private synchronized void frame(long at) throws Exception {
        int active = -1;
        for (int index = 0; index < tracking.length; index++) {
            if (tracking[index] >= 0) {
                if (active >= 0) throw new IllegalArgumentException("Multitouch is unsupported");
                active = index;
            }
        }
        if (active >= 0) {
            float x = (float)(((double)horizontal[active] - minX) / ((double)maxX - minX));
            float y = (float)(((double)vertical[active] - minY) / ((double)maxY - minY));
            float displayX = rotation == 0 ? x : rotation == 1 ? y : rotation == 2 ? 1 - x : 1 - y;
            float displayY = rotation == 0 ? y : rotation == 1 ? 1 - x : rotation == 2 ? 1 - y : x;
            lastX = Math.round(displayX * (width - 1)); lastY = Math.round(displayY * (height - 1));
            if (!touching) downTime = at;
            motion(touching ? MotionEvent.ACTION_MOVE : MotionEvent.ACTION_DOWN, at, lastX, lastY, InputDevice.SOURCE_TOUCHSCREEN, 0, 0);
            touching = true;
        } else if (touching) {
            motion(MotionEvent.ACTION_UP, at, lastX, lastY, InputDevice.SOURCE_TOUCHSCREEN, 0, 0);
            touching = false;
        }
        if (wheel != 0 || horizontalWheel != 0) {
            motion(MotionEvent.ACTION_SCROLL, at, lastX, lastY, InputDevice.SOURCE_MOUSE, wheel, horizontalWheel);
            wheel = 0; horizontalWheel = 0;
        }
    }

    private static int keyCode(int linux) {
        if (linux >= 59 && linux <= 68) return KeyEvent.KEYCODE_F1 + linux - 59;
        if (linux == 87) return KeyEvent.KEYCODE_F11;
        if (linux == 88) return KeyEvent.KEYCODE_F12;
        if (linux >= 2 && linux <= 10) return KeyEvent.KEYCODE_1 + linux - 2;
        if (linux == 11) return KeyEvent.KEYCODE_0;
        String[] letters = {"qwertyuiop", "asdfghjkl", "zxcvbnm"};
        int[] starts = {16, 30, 44};
        for (int index = 0; index < starts.length; index++) if (linux >= starts[index] && linux < starts[index] + letters[index].length()) return KeyEvent.KEYCODE_A + letters[index].charAt(linux - starts[index]) - 'a';
        switch (linux) {
            case 1: return KeyEvent.KEYCODE_ESCAPE;
            case 12: return KeyEvent.KEYCODE_MINUS;
            case 13: return KeyEvent.KEYCODE_EQUALS;
            case 14: return KeyEvent.KEYCODE_DEL;
            case 15: return KeyEvent.KEYCODE_TAB;
            case 26: return KeyEvent.KEYCODE_LEFT_BRACKET;
            case 27: return KeyEvent.KEYCODE_RIGHT_BRACKET;
            case 28: return KeyEvent.KEYCODE_ENTER;
            case 29: return KeyEvent.KEYCODE_CTRL_LEFT;
            case 39: return KeyEvent.KEYCODE_SEMICOLON;
            case 40: return KeyEvent.KEYCODE_APOSTROPHE;
            case 41: return KeyEvent.KEYCODE_GRAVE;
            case 42: return KeyEvent.KEYCODE_SHIFT_LEFT;
            case 43: return KeyEvent.KEYCODE_BACKSLASH;
            case 51: return KeyEvent.KEYCODE_COMMA;
            case 52: return KeyEvent.KEYCODE_PERIOD;
            case 53: return KeyEvent.KEYCODE_SLASH;
            case 54: return KeyEvent.KEYCODE_SHIFT_RIGHT;
            case 56: return KeyEvent.KEYCODE_ALT_LEFT;
            case 57: return KeyEvent.KEYCODE_SPACE;
            case 58: return KeyEvent.KEYCODE_CAPS_LOCK;
            case 69: return KeyEvent.KEYCODE_NUM_LOCK;
            case 70: return KeyEvent.KEYCODE_SCROLL_LOCK;
            case 97: return KeyEvent.KEYCODE_CTRL_RIGHT;
            case 100: return KeyEvent.KEYCODE_ALT_RIGHT;
            case 102: return KeyEvent.KEYCODE_MOVE_HOME;
            case 103: return KeyEvent.KEYCODE_DPAD_UP;
            case 104: return KeyEvent.KEYCODE_PAGE_UP;
            case 105: return KeyEvent.KEYCODE_DPAD_LEFT;
            case 106: return KeyEvent.KEYCODE_DPAD_RIGHT;
            case 107: return KeyEvent.KEYCODE_MOVE_END;
            case 108: return KeyEvent.KEYCODE_DPAD_DOWN;
            case 109: return KeyEvent.KEYCODE_PAGE_DOWN;
            case 110: return KeyEvent.KEYCODE_INSERT;
            case 111: return KeyEvent.KEYCODE_FORWARD_DEL;
            case 113: return KeyEvent.KEYCODE_VOLUME_MUTE;
            case 114: return KeyEvent.KEYCODE_VOLUME_DOWN;
            case 115: return KeyEvent.KEYCODE_VOLUME_UP;
            case 116: return KeyEvent.KEYCODE_POWER;
            case 125: return KeyEvent.KEYCODE_META_LEFT;
            case 126: return KeyEvent.KEYCODE_META_RIGHT;
            case 139: return KeyEvent.KEYCODE_MENU;
            case 158: return KeyEvent.KEYCODE_BACK;
            case 163: return KeyEvent.KEYCODE_MEDIA_NEXT;
            case 164: return KeyEvent.KEYCODE_MEDIA_PLAY_PAUSE;
            case 165: return KeyEvent.KEYCODE_MEDIA_PREVIOUS;
            case 172: return KeyEvent.KEYCODE_HOME;
            case 217: return KeyEvent.KEYCODE_SEARCH;
            case 325: case 330: return -1;
            default: throw new IllegalArgumentException("Unsupported Linux key for framework replay: " + linux);
        }
    }

    private void validate(Event event) {
        if (event.type == 0 && event.code == 0 && event.value == 0) return;
        if (event.type == 1 && event.value >= 0 && event.value <= 2) { keyCode(event.code); return; }
        if (event.type == 2 && (event.code == 6 || event.code == 8)) return;
        if (event.type == 3 && event.code >= 0x2f && event.code <= 0x3d) {
            if (event.code == 0x2f && (event.value < 0 || event.value >= 32)) throw new IllegalArgumentException("Invalid touch slot");
            if (event.code == 0x35 && (event.value < minX || event.value > maxX)) throw new IllegalArgumentException("Invalid horizontal coordinate");
            if (event.code == 0x36 && (event.value < minY || event.value > maxY)) throw new IllegalArgumentException("Invalid vertical coordinate");
            return;
        }
        throw new IllegalArgumentException("Unsupported framework input event");
    }

    private synchronized void apply(Event event, long at) throws Exception {
        if (event.type == 0) frame(at);
        else if (event.type == 3) {
            if (event.code == 0x2f) slot = event.value;
            else if (event.code == 0x35) horizontal[slot] = event.value;
            else if (event.code == 0x36) vertical[slot] = event.value;
            else if (event.code == 0x39) tracking[slot] = event.value;
        } else if (event.type == 1) {
            int code = keyCode(event.code);
            if (code >= 0) {
                if (event.value != 0 && !heldKeys.containsKey(code)) heldKeys.put(code, at);
                long started = heldKeys.containsKey(code) ? heldKeys.get(code) : at;
                if (event.value == 0) heldKeys.remove(code);
                if (event.value == 1) {
                    if (code == KeyEvent.KEYCODE_CAPS_LOCK) lockedMeta ^= KeyEvent.META_CAPS_LOCK_ON;
                    if (code == KeyEvent.KEYCODE_NUM_LOCK) lockedMeta ^= KeyEvent.META_NUM_LOCK_ON;
                    if (code == KeyEvent.KEYCODE_SCROLL_LOCK) lockedMeta ^= KeyEvent.META_SCROLL_LOCK_ON;
                }
                int meta = lockedMeta;
                int[] modifiers = {KeyEvent.KEYCODE_SHIFT_LEFT, KeyEvent.KEYCODE_SHIFT_RIGHT, KeyEvent.KEYCODE_CTRL_LEFT, KeyEvent.KEYCODE_CTRL_RIGHT, KeyEvent.KEYCODE_ALT_LEFT, KeyEvent.KEYCODE_ALT_RIGHT, KeyEvent.KEYCODE_META_LEFT, KeyEvent.KEYCODE_META_RIGHT};
                int[] masks = {KeyEvent.META_SHIFT_LEFT_ON, KeyEvent.META_SHIFT_RIGHT_ON, KeyEvent.META_CTRL_LEFT_ON, KeyEvent.META_CTRL_RIGHT_ON, KeyEvent.META_ALT_LEFT_ON, KeyEvent.META_ALT_RIGHT_ON, KeyEvent.META_META_LEFT_ON, KeyEvent.META_META_RIGHT_ON};
                for (int index = 0; index < modifiers.length; index++) if (heldKeys.containsKey(modifiers[index])) meta |= masks[index];
                send(new KeyEvent(started, at, event.value == 0 ? KeyEvent.ACTION_UP : KeyEvent.ACTION_DOWN, code, event.value == 2 ? 1 : 0, KeyEvent.normalizeMetaState(meta), KeyEvent.KEYCODE_UNKNOWN, event.code, KeyEvent.FLAG_FROM_SYSTEM, InputDevice.SOURCE_KEYBOARD));
            }
        } else if (event.type == 2) {
            if (event.code == 8) wheel += event.value; else horizontalWheel += event.value;
        }
    }

    private void play(Event[] events, long origin) throws Exception {
        if (origin < SystemClock.uptimeMillis() - 1000 || origin > SystemClock.uptimeMillis() + 86400000) throw new IllegalArgumentException("Invalid replay origin");
        for (Event event : events) {
            long target = origin + event.at;
            while (!disconnected) {
                long remaining = target - SystemClock.uptimeMillis();
                if (remaining <= 0) break;
                Thread.sleep(Math.min(10, remaining));
            }
            if (disconnected) return;
            if (SystemClock.uptimeMillis() > target + 1000) throw new IllegalStateException("Android delayed input by more than one second");
            apply(event, target);
        }
    }

    private synchronized void release() {
        try {
            long now = SystemClock.uptimeMillis();
            if (touching) { motion(MotionEvent.ACTION_CANCEL, now, lastX, lastY, InputDevice.SOURCE_TOUCHSCREEN, 0, 0); touching = false; }
            for (Map.Entry<Integer, Long> key : heldKeys.entrySet()) send(new KeyEvent(key.getValue(), now, KeyEvent.ACTION_UP, key.getKey(), 0));
            heldKeys.clear();
        } catch (Exception error) { System.err.println("Inspect phone: input cancellation failed"); }
    }

    private void run() throws Exception {
        Thread reader = new Thread(this::readInput); reader.setDaemon(true); reader.start();
        Runtime.getRuntime().addShutdownHook(new Thread(this::release));
        System.out.println("STUDIO_REPLAY_READY " + Process.myPid());
        Event[] prepared = null;
        try {
            String line;
            while ((line = nextLine()) != null) {
                String[] command = line.trim().split("\\s+");
                if (command.length != 2) throw new IllegalArgumentException("Invalid replay command");
                if (command[0].equals("R")) {
                    if (prepared == null) throw new IllegalStateException("Replay not prepared");
                    play(prepared, Math.round(Double.parseDouble(command[1]))); prepared = null;
                    if (!disconnected) System.out.println("STUDIO_REPLAY_DONE");
                    continue;
                }
                if (!command[0].equals("P") && !command[0].equals("B")) throw new IllegalArgumentException("Invalid replay command");
                int count = Integer.parseInt(command[1]);
                if (count < 1 || count > 1000000) throw new IllegalArgumentException("Invalid input event count");
                Event[] events = new Event[count];
                long previous = 0;
                for (int index = 0; index < count; index++) {
                    String next = nextLine();
                    if (next == null) return;
                    Event event = new Event(next); validate(event);
                    if (event.at < previous) throw new IllegalArgumentException("Input timestamps moved backwards");
                    previous = event.at; events[index] = event;
                }
                if (command[0].equals("P")) { prepared = events; System.out.println("STUDIO_REPLAY_LOADED"); }
                else { play(events, SystemClock.uptimeMillis()); if (!disconnected) System.out.println("STUDIO_REPLAY_DONE"); }
            }
        } finally { release(); }
    }

    public static void main(String[] args) {
        try { new TouchReplay(args).run(); }
        catch (Exception error) { System.err.println("Framework replay failed: " + error); System.exit(1); }
    }
}
