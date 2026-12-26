// Crée les notifications ; les toucher ouvre l'application (les nuits pour le sommeil).
package fr.charles.coros;

import android.app.*;
import android.content.*;

public class Notifier {
  // vrai si l'utilisateur a autorisé les notifications de l'app
  public static boolean enabled(Context c) {
    return c.getSystemService(NotificationManager.class).areNotificationsEnabled();
  }

  public static void show(Context c, String ident, String title, String text) {
    NotificationManager m = c.getSystemService(NotificationManager.class);
    boolean sleep = ident.equals("sleep");
    String ch = sleep ? "sommeil" : "activites";
    m.createNotificationChannel(new NotificationChannel(ch, sleep ? "Sommeil de la nuit" : "Nouvelles activités",
        NotificationManager.IMPORTANCE_DEFAULT));
    Intent i = new Intent(c, MainActivity.class)
        .putExtra("tab", sleep ? "nuits" : "")
        .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
    PendingIntent pi = PendingIntent.getActivity(c, ident.hashCode(), i,
        PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    m.notify(ident.hashCode(), new Notification.Builder(c, ch).setSmallIcon(android.R.drawable.ic_dialog_info)
        .setContentTitle(title).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
        .setContentIntent(pi).setAutoCancel(true).build());
  }
}
