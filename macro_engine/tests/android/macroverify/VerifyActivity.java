package local.androidtools.macroverify;

import android.app.Activity;
import android.os.Bundle;
import android.os.SystemClock;
import android.text.Editable;
import android.text.TextWatcher;
import android.view.GestureDetector;
import android.view.KeyEvent;
import android.view.MotionEvent;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.File;
import java.io.FileOutputStream;
import java.nio.charset.StandardCharsets;
import org.json.JSONArray;
import org.json.JSONObject;

public final class VerifyActivity extends Activity {
    private final JSONArray touches = new JSONArray();
    private final JSONArray wheels = new JSONArray();
    private final JSONArray edits = new JSONArray();
    private final JSONArray keys = new JSONArray();
    private int clicks;
    private int holds;
    private int doubles;
    private int scrollY;
    private EditText field;

    private void save() {
        try {
            JSONObject state = new JSONObject().put("clicks", clicks).put("holds", holds).put("doubles", doubles)
                .put("scrollY", scrollY).put("text", field == null ? "" : field.getText().toString())
                .put("touches", touches).put("wheels", wheels).put("edits", edits).put("keys", keys);
            File target = new File(getFilesDir(), "trace.json");
            File temporary = new File(getFilesDir(), "trace.tmp");
            try (FileOutputStream output = new FileOutputStream(temporary)) {
                output.write(state.toString().getBytes(StandardCharsets.UTF_8));
            }
            if (!temporary.renameTo(target)) throw new IllegalStateException("Cannot save trace");
        } catch (Exception error) { throw new IllegalStateException(error); }
    }

    @Override public boolean dispatchTouchEvent(MotionEvent event) {
        try {
            touches.put(new JSONObject().put("action", event.getActionMasked()).put("x", Math.round(event.getX()))
                .put("y", Math.round(event.getY())).put("time", event.getEventTime()).put("down", event.getDownTime()));
        } catch (Exception error) { throw new IllegalStateException(error); }
        boolean result = super.dispatchTouchEvent(event);
        save();
        return result;
    }

    @Override public boolean dispatchGenericMotionEvent(MotionEvent event) {
        if (event.getActionMasked() == MotionEvent.ACTION_SCROLL) {
            try { wheels.put(new JSONObject().put("vertical", event.getAxisValue(MotionEvent.AXIS_VSCROLL))
                .put("horizontal", event.getAxisValue(MotionEvent.AXIS_HSCROLL))); }
            catch (Exception error) { throw new IllegalStateException(error); }
        }
        boolean result = super.dispatchGenericMotionEvent(event);
        save();
        return result;
    }

    @Override public boolean dispatchKeyEvent(KeyEvent event) {
        try { keys.put(new JSONObject().put("action", event.getAction()).put("code", event.getKeyCode()).put("meta", event.getMetaState()).put("time", event.getEventTime())); }
        catch (Exception error) { throw new IllegalStateException(error); }
        boolean result = super.dispatchKeyEvent(event);
        save();
        return result;
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        TextView title = new TextView(this);
        title.setText("OFFLINE MACRO VERIFICATION");
        root.addView(title, new LinearLayout.LayoutParams(-1, 40));
        field = new EditText(this);
        field.setSingleLine(true);
        field.setHint("Recorded input");
        root.addView(field, new LinearLayout.LayoutParams(-1, 70));
        field.addTextChangedListener(new TextWatcher() {
            public void beforeTextChanged(CharSequence value, int start, int count, int after) {}
            public void onTextChanged(CharSequence value, int start, int before, int count) {
                try { edits.put(new JSONObject().put("text", value.toString()).put("time", SystemClock.uptimeMillis())); }
                catch (Exception error) { throw new IllegalStateException(error); }
                save();
            }
            public void afterTextChanged(Editable value) {}
        });
        LinearLayout buttons = new LinearLayout(this);
        Button tap = new Button(this);
        tap.setText("TAP");
        tap.setOnClickListener(view -> { clicks += 1; save(); });
        buttons.addView(tap, new LinearLayout.LayoutParams(300, 80));
        Button hold = new Button(this);
        hold.setText("HOLD");
        hold.setOnLongClickListener(view -> { holds += 1; save(); return true; });
        buttons.addView(hold, new LinearLayout.LayoutParams(300, 80));
        root.addView(buttons);
        TextView canvas = new TextView(this);
        canvas.setText("DOUBLE TAP / DRAG");
        canvas.setBackgroundColor(0xffccddee);
        canvas.setFocusableInTouchMode(true);
        GestureDetector detector = new GestureDetector(this, new GestureDetector.SimpleOnGestureListener() {
            @Override public boolean onDown(MotionEvent event) { return true; }
            @Override public boolean onDoubleTap(MotionEvent event) { doubles += 1; save(); return true; }
        });
        canvas.setOnTouchListener((view, event) -> { detector.onTouchEvent(event); return true; });
        root.addView(canvas, new LinearLayout.LayoutParams(-1, 160));
        ScrollView scroll = new ScrollView(this);
        LinearLayout rows = new LinearLayout(this);
        rows.setOrientation(LinearLayout.VERTICAL);
        for (int index = 0; index < 100; index++) {
            TextView row = new TextView(this);
            row.setText("Scroll row " + index);
            rows.addView(row, new LinearLayout.LayoutParams(-1, 55));
        }
        scroll.addView(rows);
        scroll.setOnScrollChangeListener((view, x, y, oldX, oldY) -> { scrollY = y; save(); });
        root.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(root);
        canvas.requestFocus();
        save();
    }
}
