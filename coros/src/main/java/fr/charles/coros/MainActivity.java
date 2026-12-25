// Affiche la page web et relaie ses demandes vers Python.
package fr.charles.coros;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.webkit.*;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;
import java.util.concurrent.*;

public class MainActivity extends Activity {
  private WebView web;
  private final ExecutorService pool = Executors.newCachedThreadPool();

  @Override protected void onCreate(Bundle state) {
    super.onCreate(state);
    if (!Python.isStarted()) Python.start(new AndroidPlatform(this));
    web = new WebView(this);
    web.getSettings().setJavaScriptEnabled(true);
    web.addJavascriptInterface(this, "Android");
    setContentView(web);
    web.loadUrl("file:///android_asset/index.html");
  }

  // Appelé par la page : exécute une fonction de coros.py puis renvoie le résultat
  @JavascriptInterface public void call(int id, String name, String arg) {
    pool.execute(() -> {
      String r = Python.getInstance().getModule("coros").callAttr("call", this, name, arg).toString();
      runOnUiThread(() -> web.evaluateJavascript("done(" + id + "," + r + ")", null));
    });
  }

  // Ouvre la page de connexion COROS dans le navigateur
  public void browse(String url) { startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url))); }
}
