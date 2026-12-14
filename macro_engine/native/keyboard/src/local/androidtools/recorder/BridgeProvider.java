package local.androidtools.recorder;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.net.Uri;
import android.os.Binder;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.util.Base64;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.FutureTask;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;

public final class BridgeProvider extends ContentProvider {
    @Override public boolean onCreate() { return true; }

    @Override public Bundle call(String method, String argument, Bundle extras) {
        int caller = Binder.getCallingUid();
        if (caller != 2000 && caller != 0 && caller != Process.myUid()) {
            throw new SecurityException("Only the authorized ADB shell can use the recorder bridge.");
        }
        FutureTask<JSONObject> task = new FutureTask<>(() -> RecorderKeyboard.command(method, extras));
        try {
            if (Looper.myLooper() == Looper.getMainLooper()) task.run();
            else new Handler(Looper.getMainLooper()).post(task);
            JSONObject result = task.get(5, TimeUnit.SECONDS);
            Bundle response = new Bundle();
            response.putString("result", Base64.encodeToString(result.toString().getBytes(StandardCharsets.UTF_8), Base64.NO_WRAP));
            return response;
        } catch (Exception error) {
            task.cancel(false);
            throw new IllegalStateException("Keyboard bridge failed; no automatic retry.", error);
        }
    }

    @Override public Cursor query(Uri uri, String[] projection, String selection, String[] args, String order) { throw new UnsupportedOperationException(); }
    @Override public String getType(Uri uri) { return null; }
    @Override public Uri insert(Uri uri, ContentValues values) { throw new UnsupportedOperationException(); }
    @Override public int delete(Uri uri, String selection, String[] args) { throw new UnsupportedOperationException(); }
    @Override public int update(Uri uri, ContentValues values, String selection, String[] args) { throw new UnsupportedOperationException(); }
}

