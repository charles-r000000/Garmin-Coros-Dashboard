// Tâche Android lancée environ toutes les 15 min, même application fermée.
package fr.charles.coros;

import android.app.job.*;
import android.content.*;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

public class CheckJob extends JobService {
  static void schedule(Context c) {
    try {
      JobScheduler s = c.getSystemService(JobScheduler.class);
      if (s.getPendingJob(1) != null) return;
      s.schedule(new JobInfo.Builder(1, new ComponentName(c, CheckJob.class))
          .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY).setPeriodic(15 * 60 * 1000L).setPersisted(true).build());
    } catch (Exception e) { android.util.Log.e("Coros", "planification", e); }
  }

  // exécute la vérification (tâche planifiée ou alarme)
  static void check(Context c) {
    try {
      if (!Python.isStarted()) Python.start(new AndroidPlatform(c.getApplicationContext()));
      Python.getInstance().getModule("coros").callAttr("background", c.getApplicationContext());
    } catch (Exception e) { android.util.Log.e("Coros", "veille", e); }
  }

  @Override public boolean onStartJob(JobParameters p) {
    new Thread(() -> {
      check(getApplicationContext());
      jobFinished(p, false);
    }).start();
    return true;
  }

  @Override public boolean onStopJob(JobParameters p) { return false; }
}
