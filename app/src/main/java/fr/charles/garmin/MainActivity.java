// Écran principal : affiche la page web et relaie ses appels vers Python.
package fr.charles.garmin;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.*;
import com.chaquo.python.*;
import com.chaquo.python.android.AndroidPlatform;
import java.util.concurrent.*;

public class MainActivity extends Activity {
  static final String URL = "file:///android_asset/index.html";
  private WebView web;
  private PyObject bridge;
  private final ExecutorService pool = Executors.newCachedThreadPool();
  private final CountDownLatch ready = new CountDownLatch(1);

  @Override protected void onCreate(Bundle state) {
    super.onCreate(state);
    if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
    web = new WebView(this);
    web.getSettings().setJavaScriptEnabled(true);
    web.getSettings().setDomStorageEnabled(true);
    web.setWebChromeClient(new WebChromeClient());
    web.setWebViewClient(new WebViewClient() {
      @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
        return !r.getUrl().toString().startsWith(URL);
      }
    });
    web.addJavascriptInterface(this, "Android");
    setContentView(web);
    pool.execute(() -> {
      try {
        bridge = Python.getInstance().getModule("bridge");
        bridge.callAttr("init", this);
      } catch (Exception e) {
        android.util.Log.e("Garmin", "init", e);
      } finally {
        ready.countDown();
      }
    });
    if (android.os.Build.VERSION.SDK_INT >= 33)
      requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
    AlarmReceiver.schedule(this);
    String recap = getIntent().getStringExtra("recap");
    web.loadUrl(recap == null ? URL : URL + "#" + target(recap));
  }

  private static String target(String recap) {
    return recap.equals("sleep") ? "nuits" : "popup=" + android.net.Uri.encode(recap);
  }

  @Override protected void onNewIntent(android.content.Intent i) {
    super.onNewIntent(i);
    String recap = i.getStringExtra("recap");
    if (recap != null) page(target(recap));
  }

  @JavascriptInterface public void call(int id, String name, String args) {
    pool.execute(() -> {
      try {
        ready.await(60, TimeUnit.SECONDS);
        if (bridge == null) { js("setStatus('Erreur interne')"); return; }
        js("_res(" + id + "," + bridge.callAttr("call", name, args).toString() + ")");
      } catch (Exception e) { js("setStatus('Erreur interne')"); }
    });
  }

  public void js(String code) { runOnUiThread(() -> web.evaluateJavascript(code, null)); }

  public void page(String hash) {
    js("location.hash=" + org.json.JSONObject.quote(hash) + ";location.reload()");
  }

  // Ouvre la demande d'autorisation « sans restriction de batterie »
  @JavascriptInterface public void allowBackground() {
    runOnUiThread(() -> {
      try {
        android.os.PowerManager pm = getSystemService(android.os.PowerManager.class);
        if (pm != null && pm.isIgnoringBatteryOptimizations(getPackageName())) return;
        startActivity(new android.content.Intent(android.provider.Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
            android.net.Uri.parse("package:" + getPackageName())));
      } catch (Exception e) {
        try { startActivity(new android.content.Intent(android.provider.Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)); } catch (Exception ignored) {}
      }
    });
  }

  @Override public void onBackPressed() {
    String u = web.getUrl();
    if (u != null && u.contains("#") && !u.endsWith("#")) page("");
    else super.onBackPressed();
  }
}
