package local.androidtools.recorder;

import android.inputmethodservice.InputMethodService;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.system.Os;
import android.system.OsConstants;
import android.system.ErrnoException;
import android.util.Base64;
import android.view.MotionEvent;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.TextView;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

public final class RecorderKeyboard extends InputMethodService {
    private static RecorderKeyboard instance;
    private static JSONArray events = new JSONArray();
    private static boolean recording;
    private static String failure;
    private static long heartbeat;
    private static long generation;
    private static String playbackToken;
    private static StringBuilder playbackBuffer;
    private static JSONArray playback;
    private static String playbackState = "idle";
    private static String playbackError;
    private static long playbackStart;
    private static long playbackHeartbeat;
    private static int playbackPid;
    private static int playbackIndex;
    private static int playbackTotal;
    private static int playbackGroup = -1;
    private static int playbackSession;
    private static InputConnection playbackConnection;
    private static Handler playbackHandler;
    private static Runnable playbackTick;
    private boolean shifted;
    private boolean symbols;
    private int session;
    private TextView banner;
    private LinearLayout root;

    private static long clock() { return SystemClock.uptimeMillis(); }

    private static void finishPlayback(String state, String error) {
        if (playbackHandler != null && playbackTick != null) playbackHandler.removeCallbacks(playbackTick);
        playbackState = state; playbackError = error; playback = null; playbackBuffer = null; playbackConnection = null;
    }

    private static boolean playerAlive() {
        try { Os.kill(playbackPid, 0); return true; }
        catch (ErrnoException error) { return error.errno == OsConstants.EPERM; }
    }

    private static void tickPlayback() {
        try {
            if (!playbackState.equals("playing")) return;
            if (!playerAlive() || clock() - playbackHeartbeat > 5000) { finishPlayback("failed", "Replay host disconnected. Scheduled input cancelled."); return; }
            JSONObject operation = playback.getJSONObject(playbackIndex);
            if (clock() > playbackStart + operation.getLong("atMs") + 1000) { finishPlayback("failed", "Android delayed input by more than one second. Replay stopped."); return; }
            if (instance == null || !instance.ready()) { finishPlayback("failed", "Intended editable field or recorder keyboard is not visible."); return; }
            InputConnection connection = instance.getCurrentInputConnection();
            int group = operation.getInt("group");
            if (group != playbackGroup) {
                playbackGroup = group; playbackConnection = connection; playbackSession = instance.session;
            } else if (connection != playbackConnection || instance.session != playbackSession) {
                finishPlayback("failed", "Editable field changed during typing. Replay stopped."); return;
            }
            String kind = operation.getString("kind");
            boolean accepted;
            if (kind.equals("type")) accepted = connection.commitText(operation.getString("text"), 1);
            else if (kind.equals("delete")) accepted = connection.deleteSurroundingTextInCodePoints(1, 0);
            else if (kind.equals("action")) accepted = connection.performEditorAction(operation.getInt("action"));
            else { instance.requestHideSelf(0); accepted = true; }
            if (!accepted) { finishPlayback("failed", "Android rejected scheduled input. No input was retried."); return; }
            playbackIndex += 1;
            if (playbackIndex == playbackTotal) finishPlayback("complete", null);
            else playbackHandler.postAtTime(playbackTick, playbackStart + playback.getJSONObject(playbackIndex).getLong("atMs"));
        } catch (Exception error) { finishPlayback("failed", "Cannot replay scheduled keyboard input."); }
    }

    private static JSONObject playbackCommand(String method, Bundle extras, JSONObject response) throws Exception {
        if (recording) return response.put("ok", false).put("error", "Cannot schedule input during recording.");
        String token = extras == null ? null : extras.getString("token");
        if (token == null || !token.matches("[A-Za-z0-9-]{1,64}")) return response.put("ok", false).put("error", "Invalid playback token.");
        if (method.equals("load-playback")) {
            if (playbackState.equals("playing")) return response.put("ok", false).put("error", "Another keyboard replay is active.");
            if ("1".equals(extras.getString("reset"))) {
                playbackToken = token; playbackBuffer = new StringBuilder(); playbackState = "loading"; playbackError = null;
            }
            if (!token.equals(playbackToken) || playbackBuffer == null) return response.put("ok", false).put("error", "Playback upload was interrupted.");
            String payload = extras.getString("payload");
            if (payload == null || payload.length() > 6000) return response.put("ok", false).put("error", "Invalid playback chunk.");
            playbackBuffer.append(new String(Base64.decode(payload, Base64.DEFAULT), StandardCharsets.UTF_8));
            if (playbackBuffer.length() > 4 * 1024 * 1024) { finishPlayback("failed", "Keyboard playback plan too large."); return response.put("ok", false).put("error", playbackError); }
            return response;
        }
        if (!token.equals(playbackToken)) return response.put("ok", false).put("error", "Playback token changed.");
        if (method.equals("cancel-playback")) { finishPlayback("cancelled", null); return response; }
        if (method.equals("playback-status")) {
            playbackHeartbeat = clock();
            return response.put("state", playbackState).put("index", playbackIndex).put("total", playbackTotal).put("error", playbackError);
        }
        if (!method.equals("arm-playback") || playbackBuffer == null || !playbackState.equals("loading")) return response.put("ok", false).put("error", "Playback is not prepared.");
        JSONArray operations = new JSONArray(playbackBuffer.toString());
        if (operations.length() < 1 || operations.length() > 200000) throw new IllegalArgumentException("Invalid playback operation count.");
        long previous = 0;
        for (int index = 0; index < operations.length(); index++) {
            JSONObject operation = operations.getJSONObject(index);
            long atMs = operation.getLong("atMs");
            String kind = operation.getString("kind");
            if (atMs < previous || atMs > 86400000 || operation.getInt("group") < 0 ||
                !(kind.equals("type") || kind.equals("delete") || kind.equals("action") || kind.equals("hide"))) throw new IllegalArgumentException("Invalid playback operation.");
            if (kind.equals("type") && (operation.getString("text").length() > 16384 || operation.getString("text").indexOf('\0') >= 0)) throw new IllegalArgumentException("Invalid playback text.");
            if (kind.equals("action") && (operation.getInt("action") < 2 || operation.getInt("action") > 7)) throw new IllegalArgumentException("Invalid playback action.");
            previous = atMs;
        }
        int pid = Integer.parseInt(extras.getString("pid", "0"));
        if (pid < 2) return response.put("ok", false).put("error", "Invalid native playback process.");
        playbackPid = pid;
        if (!playerAlive()) return response.put("ok", false).put("error", "Native replay process exited.");
        playback = operations; playbackBuffer = null; playbackIndex = 0; playbackTotal = operations.length(); playbackGroup = -1;
        playbackHeartbeat = clock(); playbackStart = clock() + 1000; playbackState = "playing";
        playbackHandler = new Handler(Looper.getMainLooper()); playbackTick = RecorderKeyboard::tickPlayback;
        playbackHandler.postAtTime(playbackTick, playbackStart + playback.getJSONObject(0).getLong("atMs"));
        return response.put("startedAt", playbackStart);
    }

    private void emit(String kind, String text) {
        if (!recording) return;
        try {
            JSONObject event = new JSONObject().put("kind", kind).put("atMs", clock()).put("session", session);
            if (text != null) event.put("text", text);
            add(event);
        } catch (Exception error) { failure = "Cannot capture keyboard event."; }
    }

    private static void add(JSONObject event) {
        if (events.length() >= 10000) failure = "Keyboard event limit reached.";
        else events.put(event);
    }

    private void updateBanner() {
        if (banner != null) banner.setText(recording
            ? "RECORDING TEXT - includes password fields" : "Ready - text capture starts with recording");
    }

    @Override public void onCreate() { super.onCreate(); instance = this; }
    @Override public void onDestroy() {
        if (playbackState.equals("playing")) finishPlayback("failed", "Recorder keyboard stopped during playback.");
        if (recording) failure = "Recorder keyboard stopped during capture.";
        recording = false;
        generation += 1;
        events = new JSONArray();
        instance = null;
        super.onDestroy();
    }
    @Override public boolean onEvaluateFullscreenMode() { return false; }

    @Override public void onStartInput(EditorInfo info, boolean restarting) {
        super.onStartInput(info, restarting);
        if (!restarting) session += 1;
        if (!restarting) emit("focus", null);
        updateBanner();
    }

    @Override public View onCreateInputView() {
        root = new LinearLayout(this) {
            @Override public boolean dispatchTouchEvent(MotionEvent event) {
                if (recording && (event.getActionMasked() == MotionEvent.ACTION_UP || event.getActionMasked() == MotionEvent.ACTION_CANCEL)) {
                    try {
                        add(new JSONObject().put("kind", "keyboardTouch").put("startMs", event.getDownTime())
                            .put("endMs", event.getEventTime()).put("atMs", clock()));
                    } catch (Exception error) { failure = "Cannot capture keyboard touch."; }
                }
                return super.dispatchTouchEvent(event);
            }
        };
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xffe9edf0);
        drawKeys();
        return root;
    }

    private void drawKeys() {
        root.removeAllViews();
        banner = new TextView(this);
        banner.setTextColor(0xff9b2020);
        banner.setTextSize(13);
        banner.setPadding(12, 8, 12, 8);
        root.addView(banner);
        updateBanner();
        String[] rows = symbols ? new String[] { "1234567890", "@#$%&*()-+", "!\"':;/?.,_" }
            : new String[] { "qwertyuiop", "asdfghjkl", "zxcvbnm" };
        for (String characters : rows) {
            LinearLayout row = new LinearLayout(this);
            root.addView(row);
            for (int index = 0; index < characters.length(); index++) {
                String value = characters.substring(index, index + 1);
                if (shifted && !symbols) value = value.toUpperCase(java.util.Locale.ROOT);
                final String key = value;
                button(row, key, 1, () -> type(key));
            }
        }
        LinearLayout controls = new LinearLayout(this);
        root.addView(controls);
        button(controls, "Shift", 1, () -> { shifted = !shifted; drawKeys(); });
        button(controls, symbols ? "ABC" : "123", 1, () -> { symbols = !symbols; drawKeys(); });
        button(controls, "Space", 2, () -> type(" "));
        button(controls, "Del", 1, this::deleteKey);
        LinearLayout actions = new LinearLayout(this);
        root.addView(actions);
        button(actions, "Newline", 1, () -> type("\n"));
        button(actions, "Action", 1, this::editorAction);
        button(actions, "Hide", 1, () -> { emit("hide", null); requestHideSelf(0); });
        button(actions, "Keyboard", 1, () -> {
            if (recording) failure = "Keyboard picker opened during capture. Keep the recorder keyboard selected.";
            ((android.view.inputmethod.InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).showInputMethodPicker();
        });
    }

    private void button(LinearLayout row, String label, int weight, Runnable action) {
        Button button = new Button(this);
        button.setText(label);
        button.setTextSize(14);
        button.setAllCaps(false);
        button.setPadding(0, 0, 0, 0);
        button.setMinWidth(0);
        button.setMinimumWidth(0);
        button.setOnClickListener(view -> action.run());
        row.addView(button, new LinearLayout.LayoutParams(0, (int) (48 * getResources().getDisplayMetrics().density), weight));
    }

    private boolean ready() {
        return getCurrentInputConnection() != null && isInputViewShown();
    }

    private void type(String text) {
        if (!ready()) return;
        if (getCurrentInputConnection().commitText(text, 1)) emit("edit", text);
        else if (recording) failure = "Text insertion rejected by Android.";
    }

    private void deleteKey() {
        if (!ready()) return;
        if (getCurrentInputConnection().deleteSurroundingTextInCodePoints(1, 0)) emit("delete", null);
        else if (recording) failure = "Deletion rejected by Android.";
    }

    private void editorAction() {
        if (!ready()) return;
        int action = getCurrentInputEditorInfo().imeOptions & EditorInfo.IME_MASK_ACTION;
        if (action == EditorInfo.IME_ACTION_NONE || action == EditorInfo.IME_ACTION_UNSPECIFIED) { type("\n"); return; }
        if (getCurrentInputConnection().performEditorAction(action)) emit("action", Integer.toString(action));
        else if (recording) failure = "Editor action rejected by Android.";
    }

    public static JSONObject command(String method, Bundle extras) throws Exception {
        JSONObject response = new JSONObject().put("ok", true).put("protocol", 1).put("recording", recording);
        if (method.equals("status")) {
            if (recording) heartbeat = clock();
            return response.put("running", instance != null).put("capturePasswords", true).put("editReplay", true).put("timedReplay", true);
        }
        if (method.equals("layout")) {
            JSONArray keys = new JSONArray();
            if (instance != null && instance.ready() && instance.root != null) {
                for (int rowIndex = 0; rowIndex < instance.root.getChildCount(); rowIndex++) {
                    View row = instance.root.getChildAt(rowIndex);
                    if (!(row instanceof LinearLayout)) continue;
                    LinearLayout buttons = (LinearLayout) row;
                    for (int index = 0; index < buttons.getChildCount(); index++) {
                        View child = buttons.getChildAt(index);
                        if (!(child instanceof Button) || !child.isShown()) continue;
                        int[] location = new int[2]; child.getLocationOnScreen(location);
                        keys.put(new JSONObject().put("label", ((Button) child).getText().toString())
                            .put("x", location[0] + child.getWidth() / 2).put("y", location[1] + child.getHeight() / 2));
                    }
                }
            }
            return response.put("visible", instance != null && instance.ready()).put("keys", keys);
        }
        if (method.equals("load-playback") || method.equals("arm-playback") || method.equals("playback-status") || method.equals("cancel-playback")) return playbackCommand(method, extras, response);
        if (method.equals("clear")) {
            recording = false; events = new JSONArray(); failure = null;
            generation += 1;
            if (instance != null) instance.updateBanner();
            return response;
        }
        if (method.equals("start")) {
            if (recording) return response.put("ok", false).put("error", "Another text capture is already active.");
            events = new JSONArray(); failure = null; recording = true;
            heartbeat = clock();
            final long capture = ++generation;
            Handler handler = new Handler(Looper.getMainLooper());
            handler.postDelayed(new Runnable() {
                @Override public void run() {
                    if (!recording || capture != generation) return;
                    if (clock() - heartbeat > 15000) {
                        recording = false; events = new JSONArray(); failure = "Host disconnected. Text capture cleared.";
                        if (instance != null) instance.updateBanner();
                    } else handler.postDelayed(this, 5000);
                }
            }, 5000);
            if (instance != null) instance.updateBanner();
            return response.put("atMs", clock());
        }
        if (method.equals("stop")) {
            if (!recording) return response.put("ok", false).put("error", "Text capture was interrupted or helper process restarted. Recording cannot be replayed.");
            recording = false;
            generation += 1;
            response.put("events", events);
            if (failure != null) response.put("ok", false).put("error", failure);
            events = new JSONArray(); failure = null;
            if (instance != null) instance.updateBanner();
            return response;
        }
        if (recording) return response.put("ok", false).put("error", "Cannot inject text while recording.");
        if (instance == null || !instance.ready()) return response.put("ok", false).put("error", "No visible recorder keyboard or editable field. Tap the intended field first.");
        if (method.equals("type")) {
            String payload = extras == null ? null : extras.getString("payload");
            if (payload == null) return response.put("ok", false).put("error", "Missing text payload.");
            String text = new String(Base64.decode(payload, Base64.DEFAULT), StandardCharsets.UTF_8);
            if (text.length() > 16384 || text.indexOf('\0') >= 0) return response.put("ok", false).put("error", "Invalid text payload.");
            return response.put("ok", instance.getCurrentInputConnection().commitText(text, 1));
        }
        if (method.equals("delete")) return response.put("ok", instance.getCurrentInputConnection().deleteSurroundingTextInCodePoints(1, 0));
        if (method.equals("action")) {
            int action = Integer.parseInt(extras.getString("action"));
            if (action < 2 || action > 7) return response.put("ok", false).put("error", "Invalid editor action.");
            return response.put("ok", instance.getCurrentInputConnection().performEditorAction(action));
        }
        if (method.equals("hide")) { instance.requestHideSelf(0); return response; }
        return response.put("ok", false).put("error", "Unknown keyboard command.");
    }
}

