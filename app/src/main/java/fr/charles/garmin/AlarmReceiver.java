// Relance la veille environ toutes les 15 min, même en veille prolongée (Doze).
package fr.charles.garmin;

import android.app.AlarmManager;
import android.app.PendingIntent;
import android.content.*;
import android.os.PowerManager;

public class AlarmReceiver extends BroadcastReceiver {
  static final long PERIOD = 15 * 60 * 1000L;

  // Alarmes « while idle » : elles passent même quand le téléphone est en veille.
  static void schedule(Context c) {
    try {
      AlarmManager am = c.getSystemService(AlarmManager.class);
      am.setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, System.currentTimeMillis() + PERIOD, pending(c));
    } catch (Exception e) { android.util.Log.e("Garmin", "alarme", e); }
    CheckJob.schedule(c);
  }

  static PendingIntent pending(Context c) {
    Intent i = new Intent(c, AlarmReceiver.class);
    return PendingIntent.getBroadcast(c, 2, i, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
  }

  @Override public void onReceive(Context c, Intent i) {
    schedule(c);  // alarme suivante
    final Context app = c.getApplicationContext();
    final PendingResult r = goAsync();
    PowerManager.WakeLock w = null;
    try {
      w = ((PowerManager) app.getSystemService(Context.POWER_SERVICE))
          .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "garmin:veille");
    } catch (Exception e) { android.util.Log.e("Garmin", "veille", e); }
    final PowerManager.WakeLock wake = w;
    new Thread(() -> {
      try {
        if (wake != null) wake.acquire(120000);
        CheckJob.check(app);
      } catch (Exception e) {
        android.util.Log.e("Garmin", "veille", e);
      } finally {
        try { if (wake != null) wake.release(); } catch (Exception ignored) {}
        r.finish();
      }
    }).start();
  }
}
