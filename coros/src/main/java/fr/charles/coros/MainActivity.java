// Affiche la page web et relaie ses demandes vers Python.
package fr.charles.coros;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.*;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.util.concurrent.*;

public class MainActivity extends Activity {
  static final String URL = "file:///android_asset/index.html";
  private WebView web, loginView;
  private final ExecutorService pool = Executors.newCachedThreadPool();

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
    if (android.os.Build.VERSION.SDK_INT >= 33)
      requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
    AlarmReceiver.schedule(this);
    String tab = getIntent().getStringExtra("tab");
    web.loadUrl(tab == null || tab.isEmpty() ? URL : URL + "#" + tab);
  }

  // Notification touchée : ouvre l'onglet demandé (les nuits pour le sommeil)
  @Override protected void onNewIntent(android.content.Intent i) {
    super.onNewIntent(i);
    String tab = i.getStringExtra("tab");
    if (tab != null && !tab.isEmpty())
      runOnUiThread(() -> web.evaluateJavascript("location.hash=" + org.json.JSONObject.quote(tab) + ";location.reload()", null));
  }

  // Appelé par la page : exécute une fonction de coros.py puis renvoie le résultat
  @JavascriptInterface public void call(int id, String name, String arg) {
    pool.execute(() -> {
      String r;
      try {
        r = Python.getInstance().getModule("coros").callAttr("call", this, name, arg).toString();
      } catch (Exception e) {
        r = "{\"error\":\"Erreur interne\"}";
      }
      final String res = r;
      runOnUiThread(() -> web.evaluateJavascript("done(" + id + "," + res + ")", null));
    });
  }

  // La connexion COROS s'affiche dans l'application, qui reste ainsi active
  public void browse(String url) {
    runOnUiThread(() -> {
      loginView = new WebView(this);
      loginView.getSettings().setJavaScriptEnabled(true);
      loginView.getSettings().setDomStorageEnabled(true);
      loginView.setWebViewClient(new WebViewClient() {
        @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
          String u = r.getUrl().toString();
          if (u.startsWith("http://localhost:8765/callback")) { send(u); return true; }
          return !u.startsWith("https://");
        }
      });
      addContentView(loginView, new android.view.ViewGroup.LayoutParams(-1, -1));
      loginView.loadUrl(url);
    });
  }

  private void send(String url) {
    Python.getInstance().getModule("coros").callAttr("redirect", url);
  }

  public void closeLogin() {
    runOnUiThread(() -> {
      if (loginView == null) return;
      ((android.view.ViewGroup) loginView.getParent()).removeView(loginView);
      loginView.destroy();
      loginView = null;
    });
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

  // Bouton retour : ferme la page de connexion
  @Override public void onBackPressed() {
    if (loginView != null) send("");
    else super.onBackPressed();
  }
}
